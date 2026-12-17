"""Unified CLI entrypoint for the EUR/GBP Z-Regime Mean Reversion bot."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional

from backtest import (
    generate_synthetic_eurgbp_m15,
    load_candles_csv,
    run_backtest,
    save_candles_csv,
)
from brokers.mt5_broker import MT5Broker, resolve_filling_mode
from brokers.paper_broker import PaperBroker
from config import BotConfig, load_config
from engine import TradingEngine, configure_logging
from models import ExecutionMode
from news_filter import NewsFilter, import_events_from_csv
from notifier import TelegramNotifier
from state_store import StateStore


def _build_overrides(args: argparse.Namespace) -> Dict[str, str]:
    ov: Dict[str, str] = {}
    if getattr(args, "exec_mode", None):
        ov["EXECUTION_MODE"] = args.exec_mode
    if getattr(args, "strategy", None):
        ov["STRATEGY_MODE"] = args.strategy
    if getattr(args, "risk", None):
        ov["RISK_PROFILE"] = args.risk
    return ov


def _build_broker(cfg: BotConfig):
    if cfg.execution_mode == ExecutionMode.PAPER:
        return PaperBroker(
            symbol=cfg.symbol,
            initial_equity=cfg.paper_initial_equity,
            account_currency=cfg.paper_account_currency,
            fixed_spread_pips=cfg.paper_fixed_spread_pips,
            commission_pips_roundturn=cfg.commission_pips_roundturn,
            slippage_pips=cfg.paper_slippage_pips,
        )
    return MT5Broker(cfg)


def cmd_run(cfg: BotConfig) -> int:
    configure_logging(cfg.log_dir)
    store = StateStore(cfg.db_path)
    nf = NewsFilter.from_json(
        cfg.calendar_path,
        blackout_minutes=cfg.news_blackout_minutes,
        fail_closed_if_stale=cfg.news_filter_fail_closed,
    )
    broker = _build_broker(cfg)
    notifier = TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id)
    engine = TradingEngine(cfg, broker, store, nf, notifier)
    try:
        engine.run_forever()
    finally:
        store.close()
    return 0


def cmd_check_mt5(cfg: BotConfig) -> int:
    """Read-only diagnostic verifying MT5 connection, account mode, symbol & filling mode."""
    broker = MT5Broker(cfg)
    try:
        broker.connect()
        acct = broker.get_account_state()
        spec = broker.get_symbol_spec(cfg.symbol)
        quote = broker.get_quote(cfg.symbol)
        filling = resolve_filling_mode(spec.filling_mode_mask, spec.trade_execution_mode)
        pip_val = broker.calc_pip_value_per_lot(cfg.symbol, quote.mid, spec.pip_size)
        m15 = broker.get_closed_candles(cfg.symbol, "M15", 5)
        info = {
            "account_login": acct.login,
            "server": acct.server,
            "is_demo": acct.is_demo,
            "trade_allowed": acct.trade_allowed,
            "currency": acct.currency,
            "balance": acct.balance,
            "equity": acct.equity,
            "symbol": spec.symbol,
            "digits": spec.digits,
            "pip_size": spec.pip_size,
            "spread_pips_now": round(quote.spread_pips(spec.pip_size), 2),
            "pip_value_per_lot": round(pip_val, 4),
            "volume_min": spec.volume_min,
            "volume_step": spec.volume_step,
            "volume_max": spec.volume_max,
            "stops_level_points": spec.trade_stops_level_points,
            "filling_mode_mask": spec.filling_mode_mask,
            "resolved_filling_enum": filling,
            "latest_closed_m15_utc": m15[-1].timestamp.isoformat() if m15 else None,
        }
        print(json.dumps(info, indent=2))
        return 0
    finally:
        broker.disconnect()


def cmd_export_mt5_csv(cfg: BotConfig, out_path: Path, bars: int) -> int:
    broker = MT5Broker(cfg)
    try:
        broker.connect()
        candles = broker.get_closed_candles(cfg.symbol, "M15", bars)
        save_candles_csv(candles, out_path)
        print(f"Exported {len(candles)} closed M15 bars to {out_path}")
        return 0
    finally:
        broker.disconnect()


def cmd_backtest(cfg: BotConfig, csv_path: Path, oos_split: Optional[float], gbpusd_rate: float) -> int:
    candles = load_candles_csv(csv_path)
    if not candles:
        print("Error: CSV contained no candles.", file=sys.stderr)
        return 1
    nf = NewsFilter.from_json(
        cfg.calendar_path,
        blackout_minutes=cfg.news_blackout_minutes,
        fail_closed_if_stale=False,
    )
    full_report = run_backtest(cfg, candles, news_filter=nf, gbpusd_rate=gbpusd_rate, label="FULL")
    print(full_report.format_text())
    if oos_split is not None and 0.1 < oos_split < 0.9:
        split_idx = int(len(candles) * oos_split)
        print()
        is_report = run_backtest(
            cfg, candles[:split_idx], news_filter=nf, gbpusd_rate=gbpusd_rate, label="IN-SAMPLE"
        )
        oos_report = run_backtest(
            cfg,
            candles,
            news_filter=nf,
            gbpusd_rate=gbpusd_rate,
            label="OUT-OF-SAMPLE",
            start_bar_index=split_idx,
        )
        print(is_report.format_text())
        print()
        print(oos_report.format_text())
    return 0


def cmd_status(cfg: BotConfig) -> int:
    if not cfg.db_path.exists():
        print(f"No state database found yet at {cfg.db_path}")
        return 0
    store = StateStore(cfg.db_path)
    try:
        print(json.dumps(store.summary_stats(), indent=2))
        trades = store.recent_closed_trades(10)
        if trades:
            print("\nRecent closed trades:")
            for t in trades:
                print(
                    f"  #{t['position_ticket']} {t['side']} {t['volume']} lots "
                    f"net={t['profit_net']:+.2f} reason={t['exit_reason']} close={t['close_time_utc']}"
                )
        return 0
    finally:
        store.close()


def main(argv: Optional[list[str]] = None) -> int:
    base_dir = Path(__file__).resolve().parent
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--env", type=Path, default=argparse.SUPPRESS, help="Path to .env file")
    common.add_argument("--exec-mode", choices=["paper", "mt5_demo", "live"], default=argparse.SUPPRESS)
    common.add_argument(
        "--strategy",
        choices=["mode_a", "mode_b", "calibrated", "calibrated_wide", "h1_mr", "h1_rsi2"],
        default=argparse.SUPPRESS,
    )
    common.add_argument("--risk", choices=["conservative", "standard", "moderate"], default=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(
        description="EUR/GBP Z-Regime Mean Reversion Trading Bot",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", parents=[common], help="Start the live/demo/paper polling engine")
    sub.add_parser("status", parents=[common], help="Display SQLite bot status and recent trades")
    sub.add_parser("check-mt5", parents=[common], help="Read-only MT5 connection & symbol diagnostics")

    p_exp = sub.add_parser("export-mt5-csv", parents=[common], help="Export closed M15 candles from MT5 to CSV")
    p_exp.add_argument("--out", type=Path, default=base_dir / "data" / "eurgbp_m15_mt5.csv")
    p_exp.add_argument("--bars", type=int, default=50000)

    p_gen = sub.add_parser("generate-sample-data", parents=[common], help="Generate synthetic EUR/GBP M15 CSV (test only)")
    p_gen.add_argument("--out", type=Path, default=base_dir / "data" / "sample_eurgbp_m15.csv")
    p_gen.add_argument("--days", type=int, default=180)
    p_gen.add_argument("--seed", type=int, default=42)

    p_bt = sub.add_parser("backtest", parents=[common], help="Run causal backtest on an M15 CSV file")
    p_bt.add_argument("--csv", type=Path, required=True)
    p_bt.add_argument("--oos-split", type=float, default=0.6)
    p_bt.add_argument("--gbpusd-rate", type=float, default=1.34)

    p_imp = sub.add_parser("import-calendar", parents=[common], help="Import high-impact news events from CSV into JSON")
    p_imp.add_argument("--csv", type=Path, required=True)

    args = parser.parse_args(argv)
    cfg = load_config(
        env_file=getattr(args, "env", None),
        overrides=_build_overrides(args),
        base_dir=base_dir,
    )

    if args.command == "run":
        return cmd_run(cfg)
    if args.command == "status":
        return cmd_status(cfg)
    if args.command == "check-mt5":
        return cmd_check_mt5(cfg)
    if args.command == "export-mt5-csv":
        return cmd_export_mt5_csv(cfg, args.out, args.bars)
    if args.command == "generate-sample-data":
        candles = generate_synthetic_eurgbp_m15(days=args.days, seed=args.seed)
        save_candles_csv(candles, args.out)
        print(f"Generated {len(candles)} synthetic M15 candles -> {args.out}")
        return 0
    if args.command == "backtest":
        return cmd_backtest(cfg, args.csv, args.oos_split, args.gbpusd_rate)
    if args.command == "import-calendar":
        added = import_events_from_csv(args.csv, cfg.calendar_path)
        print(f"Imported {added} new event(s) into {cfg.calendar_path}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
