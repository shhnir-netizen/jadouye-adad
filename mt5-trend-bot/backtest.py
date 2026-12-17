"""ONE single strictly-causal backtest & anti-overfitting research engine.

Every live strategy rule, trailing stop, gap check, spread, commission, slippage,
and overnight swap proxy executes through the exact same `strategy.py`, `risk.py`,
and `PaperBroker` code used in paper/dry-run mode. No shortcut simulators!
"""

from __future__ import annotations

import csv
import math
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from brokers.paper_broker import PaperBroker
from config import BotConfig
from instruments import get_instrument_profile
from models import Candle, Side, StrategyMode
from risk import add_trading_days, check_account_risk_gates, compute_lot_size
from strategy import PrecomputedFeatures, compute_trailing_stop, evaluate_signal_at, min_bars_required


def _norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _compute_tstat_pvalue(pnls: Sequence[float]) -> Tuple[float, float]:
    n = len(pnls)
    if n < 2:
        return 0.0, 1.0
    mean = sum(pnls) / n
    var = sum((x - mean) ** 2 for x in pnls) / (n - 1)
    if var <= 0:
        return (math.inf if mean > 0 else 0.0), (0.0 if mean > 0 else 1.0)
    t_stat = mean / math.sqrt(var / n)
    p_one = max(0.0, min(1.0, 1.0 - _norm_cdf(t_stat)))
    return t_stat, p_one


def _subset_stats(pnls: Sequence[float]) -> Dict[str, float]:
    n = len(pnls)
    if n == 0:
        return {"trades": 0, "wr": 0.0, "net": 0.0, "pf": 0.0}
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x <= 0]
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = (gw / gl) if gl > 0 else (99.9 if gw > 0 else 0.0)
    return {
        "trades": n,
        "wr": round(len(wins) / n * 100.0, 1),
        "net": round(sum(pnls), 2),
        "pf": round(pf, 2),
    }


@dataclass
class BacktestReport:
    label: str
    strategy_mode: str
    risk_profile: str
    symbol_label: str
    bars_tested: int
    years_covered: float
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
    t_stat: float
    p_value: float
    total_commission_usd: float
    total_swap_usd: float
    exits_by_reason: Dict[str, int]
    buy_stats: Dict[str, float]
    sell_stats: Dict[str, float]
    year_breakdown: Dict[str, Dict[str, float]] = field(default_factory=dict)
    trades: List[Dict[str, object]] = field(default_factory=list)
    skipped_sizing: int = 0

    @property
    def trades_per_year(self) -> float:
        return self.total_trades / self.years_covered if self.years_covered > 0 else 0.0

    def format_short(self) -> str:
        pf_s = "inf" if math.isinf(self.profit_factor) else f"{self.profit_factor:.2f}"
        sz = f" [skip_sz={self.skipped_sizing}]" if self.skipped_sizing > 0 else ""
        return (
            f"{self.label:24s} | {self.total_trades:3d}T ({self.trades_per_year:4.0f}/yr) "
            f"WR={self.win_rate_pct:4.1f}% PF={pf_s:>4s} ret={self.return_pct:+6.2f}% "
            f"DD={self.max_drawdown_pct:5.2f}% t={self.t_stat:+5.2f} p={self.p_value:.3f} "
            f"swap={self.total_swap_usd:+.0f}{sz}"
        )

    def format_text(self) -> str:
        pf_s = "inf" if math.isinf(self.profit_factor) else f"{self.profit_factor:.2f}"
        lines = [
            f"=== Backtest Report ({self.label}) ===",
            f"Strategy: {self.strategy_mode} | Symbol(s): {self.symbol_label} | Risk: {self.risk_profile} | Bars: {self.bars_tested} (~{self.years_covered:.2f}y)",
            f"Equity: {self.initial_equity:.2f} -> {self.final_equity:.2f} ({self.return_pct:+.2f}%, net {self.net_pnl:+.2f})",
            f"Trades: {self.total_trades} ({self.trades_per_year:.1f}/yr, W={self.wins}/L={self.losses}) | WR: {self.win_rate_pct:.2f}%",
            f"PF: {pf_s} | MaxDD: {self.max_drawdown_pct:.2f}% | t-stat: {self.t_stat:+.2f} (p={self.p_value:.4f})",
            f"Expectancy/Trade: {self.expectancy_usd:+.2f} | AvgWin: {self.avg_win_usd:+.2f} | AvgLoss: {self.avg_loss_usd:+.2f}",
            f"Costs -> Commission: {self.total_commission_usd:+.2f} | Swap: {self.total_swap_usd:+.2f}",
            f"BUY: {self.buy_stats['trades']}T WR={self.buy_stats['wr']}% PF={self.buy_stats['pf']} net={self.buy_stats['net']:+.2f} | "
            f"SELL: {self.sell_stats['trades']}T WR={self.sell_stats['wr']}% PF={self.sell_stats['pf']} net={self.sell_stats['net']:+.2f}",
            f"Exits: {self.exits_by_reason}",
        ]
        if self.year_breakdown:
            yr_parts = [f"{y}:{st['net']:+.0f}({int(st['trades'])}T)" for y, st in sorted(self.year_breakdown.items())]
            lines.append("Years: " + " | ".join(yr_parts))
        return "\n".join(lines)


def load_candles_csv(csv_path: Path) -> List[Candle]:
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
                norm = raw_ts.replace(".", "-") if len(raw_ts) >= 10 and raw_ts[4] == "." else raw_ts
                dt = datetime.fromisoformat(norm)
                dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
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
    dedup = {c.timestamp: c for c in candles}
    return [dedup[k] for k in sorted(dedup.keys())]


def save_candles_csv(candles: Sequence[Candle], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["timestamp", "open", "high", "low", "close", "volume"])
        for c in candles:
            w.writerow([c.timestamp.isoformat(), c.open, c.high, c.low, c.close, c.volume])


def generate_synthetic_trend_bars(
    symbol: str = "EURUSD",
    years: float = 5.0,
    seed: int = 42,
    timeframe: str = "H4",
) -> List[Candle]:
    """Generate multi-regime trending + choppy bars for software testing ONLY (never for live decisions!)."""
    rng = random.Random(seed)
    prof = get_instrument_profile(symbol)
    base_map = {
        "EURUSD": (1.0800, 0.0028),
        "GBPUSD": (1.2800, 0.0036),
        "USDJPY": (148.00, 0.50),
        "XAUUSD": (2350.0, 12.5),
    }
    price, vol = base_map.get(prof.base_symbol, (1.0800, 0.0028))
    step_h = 4 if timeframe == "H4" else 1
    if timeframe == "H1":
        vol *= 0.5
    bars: List[Candle] = []
    cur = datetime(2022, 1, 3, 0, 0, tzinfo=timezone.utc)
    end = cur + timedelta(days=int(365 * years))
    drift = 0.0
    rem = 0
    while cur < end:
        if cur.weekday() >= 5:
            cur += timedelta(hours=step_h)
            continue
        if rem <= 0:
            r = rng.random()
            if r < 0.45:
                drift = 0.0
                rem = rng.randint(40, 140)
            else:
                drift = rng.choice([-1.0, 1.0]) * vol * rng.uniform(0.18, 0.35)
                rem = rng.randint(50, 180)
        rem -= 1
        o = price
        c = max(prof.pip_size * 100, o + drift + rng.gauss(0.0, vol))
        wu = abs(rng.gauss(0.0, vol * 0.55))
        wd = abs(rng.gauss(0.0, vol * 0.55))
        bars.append(
            Candle(
                timestamp=cur,
                open=round(o, prof.digits),
                high=round(max(o, c) + wu, prof.digits),
                low=round(min(o, c) - wd, prof.digits),
                close=round(c, prof.digits),
                volume=float(rng.randint(400, 4000)),
            )
        )
        price = c
        cur += timedelta(hours=step_h)
    return bars


def _finalize_report(
    cfg: BotConfig,
    label: str,
    symbol_label: str,
    bars_tested: int,
    first_ts: Optional[datetime],
    last_ts: Optional[datetime],
    final_equity: float,
    max_dd_pct: float,
    trades: List[Dict[str, object]],
    exits_by_reason: Dict[str, int],
    total_comm: float,
    total_swap: float,
    skipped_sizing: int = 0,
) -> BacktestReport:
    pnls = [float(t["profit_net"]) for t in trades]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x <= 0]
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = (gw / gl) if gl > 0 else (math.inf if gw > 0 else 0.0)
    t_stat, p_val = _compute_tstat_pvalue(pnls)
    buys = [float(t["profit_net"]) for t in trades if t["side"] == "BUY"]
    sells = [float(t["profit_net"]) for t in trades if t["side"] == "SELL"]
    by_year: Dict[str, List[float]] = {}
    for t in trades:
        yr = str(t["close_time"])[:4]
        by_year.setdefault(yr, []).append(float(t["profit_net"]))
    year_breakdown = {yr: _subset_stats(vals) for yr, vals in by_year.items()}
    years = ((last_ts - first_ts).total_seconds() / (365.25 * 86400.0)) if (first_ts and last_ts and last_ts > first_ts) else 0.0
    net_pnl = final_equity - cfg.paper_initial_equity
    n = len(trades)
    return BacktestReport(
        label=label,
        strategy_mode=cfg.strategy_mode.value,
        risk_profile=cfg.risk_profile.name.value,
        symbol_label=symbol_label,
        bars_tested=bars_tested,
        years_covered=max(0.0, years),
        initial_equity=cfg.paper_initial_equity,
        final_equity=round(final_equity, 2),
        net_pnl=round(net_pnl, 2),
        return_pct=round(net_pnl / cfg.paper_initial_equity * 100.0, 2),
        total_trades=n,
        wins=len(wins),
        losses=len(losses),
        win_rate_pct=round(len(wins) / n * 100.0, 2) if n else 0.0,
        profit_factor=pf,
        max_drawdown_pct=round(max_dd_pct, 2),
        expectancy_usd=round(net_pnl / n, 2) if n else 0.0,
        avg_win_usd=round(gw / len(wins), 2) if wins else 0.0,
        avg_loss_usd=round(sum(losses) / len(losses), 2) if losses else 0.0,
        t_stat=round(t_stat, 2),
        p_value=round(p_val, 4),
        total_commission_usd=round(total_comm, 2),
        total_swap_usd=round(total_swap, 2),
        exits_by_reason=exits_by_reason,
        buy_stats=_subset_stats(buys),
        sell_stats=_subset_stats(sells),
        year_breakdown=year_breakdown,
        trades=trades,
        skipped_sizing=skipped_sizing,
    )


def run_portfolio_backtest(
    cfg: BotConfig,
    bars_by_symbol: Mapping[str, Sequence[Candle]],
    label: str = "PORTFOLIO",
    start_ts: Optional[datetime] = None,
    end_ts: Optional[datetime] = None,
    cost_multiplier: float = 1.0,
) -> BacktestReport:
    """Simultaneous multi-symbol strictly-causal event-driven backtest.

    Processes every closed bar in chronological timestamp order across all symbols,
    sharing equity, `max_open_positions`, daily/weekly risk caps, swaps, and trailing SL.
    """
    broker = PaperBroker(
        initial_equity=cfg.paper_initial_equity,
        account_currency=cfg.paper_account_currency,
        commission_pips_roundturn=cfg.commission_pips_roundturn,
        slippage_pips=cfg.paper_slippage_pips,
        cost_multiplier=cost_multiplier,
    )
    bar_dur = timedelta(hours=4) if cfg.timeframe == "H4" else timedelta(hours=1)
    req_bars = min_bars_required(cfg)
    feats_by_symbol: Dict[str, PrecomputedFeatures] = {
        sym: PrecomputedFeatures(cfg, bars) for sym, bars in bars_by_symbol.items()
    }

    # Flatten timeline events: (timestamp, symbol, idx_in_symbol)
    events: List[Tuple[datetime, str, int]] = []
    for sym, bars in bars_by_symbol.items():
        for i, b in enumerate(bars):
            if end_ts is not None and b.timestamp >= end_ts:
                break
            events.append((b.timestamp, sym, i))
    events.sort(key=lambda x: (x[0], x[1]))

    pending_entries: Dict[str, Tuple[Side, float, float, float]] = {}  # sym -> (side, lots, sl_pips, tp_pips)
    extremes: Dict[int, Tuple[float, float]] = {}  # ticket -> (high_since_entry, low_since_entry)
    trades: List[Dict[str, object]] = []
    exits_by_reason: Dict[str, int] = {}
    skipped_sizing = 0
    peak_eq = cfg.paper_initial_equity
    max_dd = 0.0
    total_comm = 0.0
    total_swap = 0.0
    consec_losses = 0
    cooldown_until: Optional[datetime] = None
    day_anchor: Dict[str, float] = {}
    week_anchor: Dict[str, float] = {}
    trades_by_day: Dict[str, int] = {}
    pnl_by_day: Dict[str, float] = {}
    pnl_by_week: Dict[str, float] = {}
    bars_tested = 0
    first_eval_ts: Optional[datetime] = None
    last_eval_ts: Optional[datetime] = None

    def _record(deal: object) -> None:
        nonlocal consec_losses, cooldown_until, peak_eq, max_dd, total_comm, total_swap
        net = float(deal.profit_net)  # type: ignore[attr-defined]
        comm = float(deal.commission)  # type: ignore[attr-defined]
        swp = float(deal.swap)  # type: ignore[attr-defined]
        reason = str(deal.exit_reason)  # type: ignore[attr-defined]
        cdt: datetime = deal.close_time  # type: ignore[attr-defined]
        total_comm += comm
        total_swap += swp
        extremes.pop(int(deal.position_ticket), None)  # type: ignore[attr-defined]
        dk = cdt.date().isoformat()
        wk = (cdt.date() - timedelta(days=cdt.weekday())).isoformat()
        pnl_by_day[dk] = pnl_by_day.get(dk, 0.0) + net
        pnl_by_week[wk] = pnl_by_week.get(wk, 0.0) + net
        exits_by_reason[reason] = exits_by_reason.get(reason, 0) + 1
        trades.append(
            {
                "symbol": deal.symbol,  # type: ignore[attr-defined]
                "side": deal.side.value,  # type: ignore[attr-defined]
                "volume": deal.volume,  # type: ignore[attr-defined]
                "open_time": deal.open_time.isoformat(),  # type: ignore[attr-defined]
                "close_time": cdt.isoformat(),
                "open_price": round(deal.open_price, 5),  # type: ignore[attr-defined]
                "close_price": round(deal.close_price, 5),  # type: ignore[attr-defined]
                "commission": round(comm, 2),
                "swap": round(swp, 2),
                "profit_net": round(net, 2),
                "exit_reason": reason,
            }
        )
        if net < 0:
            consec_losses += 1
            if cfg.risk_profile.cooldown_trading_days > 0 and consec_losses >= cfg.risk_profile.max_consecutive_losses:
                cooldown_until = add_trading_days(cdt, cfg.risk_profile.cooldown_trading_days)
        else:
            consec_losses = 0
        if broker.equity > peak_eq:
            peak_eq = broker.equity
        if peak_eq > 0:
            dd = (peak_eq - broker.equity) / peak_eq * 100.0
            if dd > max_dd:
                max_dd = dd

    for ts, sym, idx in events:
        bars = bars_by_symbol[sym]
        bar = bars[idx]
        spec = broker.get_symbol_spec(sym)

        # 1. Execute queued signal from previous closed bar at THIS bar's open
        if sym in pending_entries:
            side, lots, sl_pips, tp_pips = pending_entries.pop(sym)
            if len(broker.get_open_positions(None, cfg.magic_number)) < cfg.max_open_positions:
                broker.feed_market_state(sym, [], now_utc=bar.timestamp, mid_price=bar.open)
                q = broker.get_quote(sym)
                ref = q.ask if side == Side.BUY else q.bid
                sl_px = ref - sl_pips * spec.pip_size if side == Side.BUY else ref + sl_pips * spec.pip_size
                tp_px = (ref + tp_pips * spec.pip_size if side == Side.BUY else ref - tp_pips * spec.pip_size) if tp_pips > 0 else 0.0
                res = broker.open_market_order(sym, side, lots, sl_px, tp_px, cfg.magic_number, "BT", cfg.max_slippage_points)
                if res.success and res.ticket is not None:
                    fp = res.fill_price or ref
                    extremes[res.ticket] = (fp, fp)
                    dk_o = bar.timestamp.date().isoformat()
                    trades_by_day[dk_o] = trades_by_day.get(dk_o, 0) + 1

        # 2. Overnight swap proxy
        broker.accrue_swap_if_new_day(sym, bar)

        # 3. Check gap/SL/TP exits conservatively on current bar
        for d in broker.process_bar_exits(sym, bar):
            _record(d)

        # Count evaluation window
        in_window = start_ts is None or ts >= start_ts
        if in_window:
            bars_tested += 1
            if first_eval_ts is None:
                first_eval_ts = ts
            last_eval_ts = ts

        # 4. Update trailing stop strictly at bar close (takes effect starting NEXT bar!)
        sym_open = broker.get_open_positions(sym, cfg.magic_number)
        if sym_open:
            window = bars[max(0, idx - cfg.preset.donchian_exit_len - 2) : idx + 1]
            atr_now = feats_by_symbol[sym].atr14[idx]
            for pos in sym_open:
                hi_e, lo_e = extremes.get(pos.ticket, (pos.open_price, pos.open_price))
                hi_e = max(hi_e, bar.high)
                lo_e = min(lo_e, bar.low)
                extremes[pos.ticket] = (hi_e, lo_e)
                new_sl = compute_trailing_stop(
                    cfg, pos.side, pos.sl, window, spec.pip_size, hi_e, lo_e, atr_override=atr_now
                )
                if new_sl is not None:
                    broker.modify_position_sltp(pos, new_sl, pos.tp)
            continue

        # 5. Evaluate entry strictly after warmup & inside [start_ts, end_ts)
        if not in_window or idx < req_bars:
            continue

        decision_time = bar.timestamp + bar_dur
        dk = decision_time.date().isoformat()
        wk = (decision_time.date() - timedelta(days=decision_time.weekday())).isoformat()
        d_start = day_anchor.setdefault(dk, broker.equity)
        w_start = week_anchor.setdefault(wk, broker.equity)
        total_open = len(broker.get_open_positions(None, cfg.magic_number))

        ok, _ = check_account_risk_gates(
            cfg=cfg,
            account=broker.get_account_state(),
            open_positions_count=total_open,
            trades_today=trades_by_day.get(dk, 0),
            daily_realized_pnl=pnl_by_day.get(dk, 0.0),
            daily_start_equity=d_start,
            weekly_realized_pnl=pnl_by_week.get(wk, 0.0),
            weekly_start_equity=w_start,
            cooldown_until=cooldown_until,
            now_utc=decision_time,
        )
        if not ok:
            continue

        spread_now = broker._spread_pips(sym)
        sig = evaluate_signal_at(
            cfg, sym, bars, idx, feats_by_symbol[sym], spec.pip_size, spread_now, now_utc=decision_time
        )
        if not sig.allowed or sig.side is None:
            continue

        pip_val = broker.calc_pip_value_per_lot(sym, bar.close, spec.pip_size)
        lots, _ = compute_lot_size(broker.equity, cfg.risk_profile.risk_per_trade_pct, sig.sl_pips, pip_val, spec)
        if lots > 0:
            pending_entries[sym] = (sig.side, lots, sig.sl_pips, sig.tp_pips)
        else:
            skipped_sizing += 1

    # Close remaining open positions at end of sample for clean mark-to-market accounting
    for sym, bars in bars_by_symbol.items():
        elig = [b for b in bars if end_ts is None or b.timestamp < end_ts]
        if not elig:
            continue
        last = elig[-1]
        broker.feed_market_state(sym, [], now_utc=last.timestamp + bar_dur, mid_price=last.close)
        for p in broker.get_open_positions(sym, cfg.magic_number):
            res = broker.close_position(p, cfg.max_slippage_points, "end_of_test")
            if res.success:
                d = broker.get_closed_deal(p.ticket, p.open_time)
                if d is not None:
                    _record(d)

    sym_label = ",".join(sorted(bars_by_symbol.keys()))
    return _finalize_report(
        cfg=cfg,
        label=label,
        symbol_label=sym_label,
        bars_tested=bars_tested,
        first_ts=first_eval_ts,
        last_ts=last_eval_ts,
        final_equity=broker.equity,
        max_dd_pct=max_dd,
        trades=trades,
        exits_by_reason=exits_by_reason,
        total_comm=total_comm,
        total_swap=total_swap,
        skipped_sizing=skipped_sizing,
    )


def run_backtest(
    cfg: BotConfig,
    symbol: str,
    bars: Sequence[Candle],
    label: str = "FULL",
    start_ts: Optional[datetime] = None,
    end_ts: Optional[datetime] = None,
    cost_multiplier: float = 1.0,
) -> BacktestReport:
    return run_portfolio_backtest(
        cfg=cfg,
        bars_by_symbol={symbol: bars},
        label=label,
        start_ts=start_ts,
        end_ts=end_ts,
        cost_multiplier=cost_multiplier,
    )


def _split_timestamp(bars_by_symbol: Mapping[str, Sequence[Candle]], oos_split: float) -> Optional[datetime]:
    all_ts = sorted({b.timestamp for bars in bars_by_symbol.values() for b in bars})
    if len(all_ts) < 10:
        return None
    return all_ts[int(len(all_ts) * oos_split)]


def _verdict(full_r: BacktestReport, oos_r: BacktestReport, stress_15: BacktestReport) -> str:
    if (
        full_r.total_trades >= 150
        and full_r.profit_factor >= 1.15
        and oos_r.profit_factor >= 1.15
        and stress_15.profit_factor >= 1.05
        and full_r.p_value < 0.05
        and full_r.max_drawdown_pct <= 20.0
    ):
        return "PASS (worthy of 60-day mt5_demo forward test)"
    if full_r.profit_factor >= 1.08 and oos_r.profit_factor >= 1.00 and full_r.total_trades >= 60:
        return "MARGINAL (needs more data/testing; do NOT trade live)"
    return "REJECT (insufficient edge after costs/swap/OOS)"


def run_research_suite(
    base_cfg: BotConfig,
    bars_by_symbol: Mapping[str, Sequence[Candle]],
    oos_split: float = 0.6,
) -> str:
    """Run complete honest anti-overfitting research directly through run_portfolio_backtest."""
    split_ts = _split_timestamp(bars_by_symbol, oos_split)
    lines: List[str] = [
        "=========================================================================",
        "  OFFICIAL CAUSAL RESEARCH REPORT (single engine, zero shortcut scripts)",
        f"  Symbols: {', '.join(sorted(bars_by_symbol.keys()))} | TF: {base_cfg.timeframe} | Risk/Trade: {base_cfg.risk_profile.risk_per_trade_pct}% | MaxOpen: {base_cfg.max_open_positions}",
        f"  Split (IS/OOS): {int(oos_split*100)}/{int((1-oos_split)*100)} @ {split_ts.isoformat() if split_ts else 'N/A'}",
        "=========================================================================",
    ]

    neighborhoods: Dict[StrategyMode, List[Tuple[str, Dict[str, object]]]] = {
        StrategyMode.DONCHIAN_ATR: [
            ("N15_ex8", {"donchian_entry_len": 15, "donchian_exit_len": 8}),
            ("N20_ex10", {"donchian_entry_len": 20, "donchian_exit_len": 10}),
            ("N30_ex15", {"donchian_entry_len": 30, "donchian_exit_len": 15}),
            ("N40_ex20", {"donchian_entry_len": 40, "donchian_exit_len": 20}),
            ("N55_ex20", {"donchian_entry_len": 55, "donchian_exit_len": 20}),
            ("N20_noEMA", {"donchian_entry_len": 20, "donchian_exit_len": 10, "use_trend_filter": False}),
        ],
        StrategyMode.EMA_PULLBACK: [
            ("ADX15_RR2.5", {"adx_min": 15.0, "tp_atr_mult": 5.0}),
            ("ADX20_RR2.5", {"adx_min": 20.0, "tp_atr_mult": 5.0}),
            ("ADX25_RR2.5", {"adx_min": 25.0, "tp_atr_mult": 5.0}),
            ("ADX20_RR3.0", {"adx_min": 20.0, "tp_atr_mult": 6.0}),
        ],
        StrategyMode.TSMOM_VOL: [
            ("LB80_z0.5", {"tsmom_lookback": 80, "tsmom_z_min": 0.5}),
            ("LB120_z0.5", {"tsmom_lookback": 120, "tsmom_z_min": 0.5}),
            ("LB180_z0.5", {"tsmom_lookback": 180, "tsmom_z_min": 0.5}),
            ("LB120_z0.3", {"tsmom_lookback": 120, "tsmom_z_min": 0.3}),
        ],
        StrategyMode.BOLLINGER_BREAK: [
            ("SQ0.25", {"bb_squeeze_pct": 0.25}),
            ("SQ0.35", {"bb_squeeze_pct": 0.35}),
            ("SQ0.50", {"bb_squeeze_pct": 0.50}),
            ("SQ0.35_noEMA", {"bb_squeeze_pct": 0.35, "use_trend_filter": False}),
        ],
    }

    for mode in StrategyMode:
        print(f"[research] Evaluating {mode.value}...", flush=True)
        cfg_m = base_cfg.replace_mode(mode)
        lines.append(f"\n--- STRATEGY: {mode.value.upper()} ---")
        full_r = run_portfolio_backtest(cfg_m, bars_by_symbol, label="PORTFOLIO_FULL")
        is_r = run_portfolio_backtest(cfg_m, bars_by_symbol, label="PORTFOLIO_IS", end_ts=split_ts)
        oos_r = run_portfolio_backtest(cfg_m, bars_by_symbol, label="PORTFOLIO_OOS", start_ts=split_ts)
        s15 = run_portfolio_backtest(cfg_m, bars_by_symbol, label="COST_1.5X", cost_multiplier=1.5)
        s20 = run_portfolio_backtest(cfg_m, bars_by_symbol, label="COST_2.0X", cost_multiplier=2.0)

        for r in (full_r, is_r, oos_r, s15, s20):
            lines.append("  " + r.format_short())
        lines.append(
            f"  Direction -> BUY: {full_r.buy_stats['trades']}T PF={full_r.buy_stats['pf']} net={full_r.buy_stats['net']:+.0f} | "
            f"SELL: {full_r.sell_stats['trades']}T PF={full_r.sell_stats['pf']} net={full_r.sell_stats['net']:+.0f}"
        )
        if full_r.year_breakdown:
            yr_s = " | ".join(f"{y}:{st['net']:+.0f}({int(st['trades'])}T)" for y, st in sorted(full_r.year_breakdown.items()))
            lines.append(f"  Yearly -> {yr_s}")

        lines.append("  Per-Symbol (FULL | OOS PF):")
        for sym, bars in sorted(bars_by_symbol.items()):
            sf = run_backtest(cfg_m, sym, bars, label=sym)
            so = run_backtest(cfg_m, sym, bars, label=f"{sym}_OOS", start_ts=split_ts)
            so_pf = "inf" if math.isinf(so.profit_factor) else f"{so.profit_factor:.2f}"
            lines.append(f"    {sf.format_short()} | OOS_PF={so_pf}")

        lines.append("  Neighborhood (PORTFOLIO FULL | OOS PF):")
        for tag, kw in neighborhoods[mode]:
            cfg_n = cfg_m.replace_preset(**kw)
            nf = run_portfolio_backtest(cfg_n, bars_by_symbol, label=tag)
            no = run_portfolio_backtest(cfg_n, bars_by_symbol, label=f"{tag}_OOS", start_ts=split_ts)
            no_pf = "inf" if math.isinf(no.profit_factor) else f"{no.profit_factor:.2f}"
            lines.append(f"    {nf.format_short()} | OOS_PF={no_pf}")

        lines.append(f"  >>> VERDICT: {_verdict(full_r, oos_r, s15)}")

    return "\n".join(lines)
