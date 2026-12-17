"""Unified CLI for multi-symbol H4/H1 trend & breakout research and MT5 execution."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional

from backtest import (
    generate_synthetic_trend_bars,
    load_candles_csv,
    run_portfolio_backtest,
    run_research_suite,
    save_candles_csv,
)
from brokers.mt5_broker import MT5Broker, resolve_filling_mode
from brokers.paper_broker import PaperBroker
from config import BotConfig, load_config
from engine import TradingEngine, configure_logging
from models import Candle, ExecutionMode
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
    if getattr(args, "timeframe", None):
        ov["TIMEFRAME"] = args.timeframe
    if getattr(args, "symbols", None):
        ov["SYMBOLS"] = args.symbols
    return ov


def _build_broker(cfg: BotConfig):
    if cfg.execution_mode == ExecutionMode.PAPER:
        return PaperBroker(
            initial_equity=cfg.paper_initial_equity,
            account_currency=cfg.paper_account_currency,
            commission_pips_roundturn=cfg.commission_pips_roundturn,
            slippage_pips=cfg.paper_slippage_pips,
        )
    return MT5Broker(cfg)


def _load_symbol_data_dir(data_dir: Path, symbols: List[str], timeframe: str) -> Dict[str, List[Candle]]:
    out: Dict[str, List[Candle]] = {}
    for sym in symbols:
        p = data_dir / f"{sym.lower()}_{timeframe.lower()}.csv"
        if p.exists():
            out[sym] = load_candles_csv(p)
        else:
            print(f"[WARN] Missing CSV: {p} (skipping {sym})", file=sys.stderr)
    return out


def cmd_check_mt5(cfg: BotConfig) -> int:
    broker = MT5Broker(cfg)
    try:
        broker.connect()
        acct = broker.get_account_state()
        syms_out = []
        for sym in cfg.symbols:
            spec = broker.get_symbol_spec(sym)
            q = broker.get_quote(sym)
            bars = broker.get_closed_candles(sym, cfg.timeframe, 3)
            syms_out.append(
                {
                    "symbol": sym,
                    "digits": spec.digits,
                    "pip_size": spec.pip_size,
                    "spread_pips_now": round(q.spread_pips(spec.pip_size), 2),
                    "pip_value_per_lot": round(broker.calc_pip_value_per_lot(sym, q.mid, spec.pip_size), 4),
                    "volume_min": spec.volume_min,
                    "filling_enum": resolve_filling_mode(spec.filling_mode_mask, spec.trade_execution_mode),
                    "latest_closed_bar_utc": bars[-1].timestamp.isoformat() if bars else None,
                }
            )
        print(
            json.dumps(
                {
                    "is_demo": acct.is_demo,
                    "trade_allowed": acct.trade_allowed,
                    "server": acct.server,
                    "currency": acct.currency,
                    "balance": acct.balance,
                    "equity": acct.equity,
                    "timeframe": cfg.timeframe,
                    "symbols": syms_out,
                },
                indent=2,
            )
        )
        return 0
    finally:
        broker.disconnect()


def cmd_export_multi(cfg: BotConfig, data_dir: Path, bars: int) -> int:
    broker = MT5Broker(cfg)
    try:
        broker.connect()
        data_dir.mkdir(parents=True, exist_ok=True)
        for sym in cfg.symbols:
            try:
                candles = broker.get_closed_candles(sym, cfg.timeframe, bars)
                out_p = data_dir / f"{sym.lower()}_{cfg.timeframe.lower()}.csv"
                save_candles_csv(candles, out_p)
                first = candles[0].timestamp.date().isoformat() if candles else "?"
                last = candles[-1].timestamp.date().isoformat() if candles else "?"
                print(f"Exported {len(candles):6d} {cfg.timeframe} bars for {sym:10s} ({first} -> {last}) -> {out_p}")
            except Exception as exc:
                print(f"[ERROR] {sym}: {exc}", file=sys.stderr)
        return 0
    finally:
        broker.disconnect()


def cmd_backtest(cfg: BotConfig, data_dir: Path, oos_split: float) -> int:
    bars_map = _load_symbol_data_dir(data_dir, cfg.symbols, cfg.timeframe)
    if not bars_map:
        print("Error: no CSV files found in data directory.", file=sys.stderr)
        return 1
    full_r = run_portfolio_backtest(cfg, bars_map, label="FULL")
    print(full_r.format_text())
    if 0.1 < oos_split < 0.9:
        all_ts = sorted({b.timestamp for bars in bars_map.values() for b in bars})
        split_ts = all_ts[int(len(all_ts) * oos_split)]
        print()
        print(run_portfolio_backtest(cfg, bars_map, label="IN-SAMPLE", end_ts=split_ts).format_text())
        print()
        print(run_portfolio_backtest(cfg, bars_map, label="OUT-OF-SAMPLE", start_ts=split_ts).format_text())
    return 0


def cmd_research(cfg: BotConfig, data_dir: Path, oos_split: float, out_path: Optional[Path]) -> int:
    bars_map = _load_symbol_data_dir(data_dir, cfg.symbols, cfg.timeframe)
    if not bars_map:
        print("Error: no CSV files found in data directory.", file=sys.stderr)
        return 1
    report = run_research_suite(cfg, bars_map, oos_split=oos_split)
    print(report)
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding="utf-8")
        print(f"\nSaved research report to {out_path}")
    return 0


def cmd_run(cfg: BotConfig) -> int:
    configure_logging(cfg.log_dir)
    store = StateStore(cfg.db_path)
    broker = _build_broker(cfg)
    notifier = TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id)
    engine = TradingEngine(cfg, broker, store, notifier)
    try:
        engine.run_forever()
    finally:
        store.close()
    return 0


def cmd_status(cfg: BotConfig) -> int:
    if not cfg.db_path.exists():
        print(f"No state database found yet at {cfg.db_path}")
        return 0
    store = StateStore(cfg.db_path)
    try:
        print(json.dumps(store.summary_stats(), indent=2))
        for t in store.recent_closed_trades(10):
            print(
                f"  #{t['position_ticket']} {t['symbol']} {t['side']} {t['volume']} "
                f"net={t['profit_net']:+.2f} swap={t['swap']:+.2f} reason={t['exit_reason']} close={t['close_time_utc']}"
            )
        return 0
    finally:
        store.close()


def main(argv: Optional[list[str]] = None) -> int:
    base_dir = Path(__file__).resolve().parent
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--env", type=Path, default=argparse.SUPPRESS)
    common.add_argument("--exec-mode", choices=["paper", "mt5_demo", "live"], default=argparse.SUPPRESS)
    common.add_argument(
        "--strategy",
        choices=["donchian_atr", "ema_pullback", "tsmom_vol", "bollinger_break"],
        default=argparse.SUPPRESS,
    )
    common.add_argument("--risk", choices=["conservative", "standard", "moderate"], default=argparse.SUPPRESS)
    common.add_argument("--timeframe", choices=["H1", "H4"], default=argparse.SUPPRESS)
    common.add_argument("--symbols", type=str, default=argparse.SUPPRESS, help="Comma-separated MT5 symbols")

    parser = argparse.ArgumentParser(description="Multi-Symbol H4/H1 Trend & Breakout MT5 Bot", parents=[common])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", parents=[common])
    sub.add_parser("status", parents=[common])
    sub.add_parser("check-mt5", parents=[common])

    p_exp = sub.add_parser("export-mt5-multi", parents=[common])
    p_exp.add_argument("--data-dir", type=Path, default=base_dir / "data")
    p_exp.add_argument("--bars", type=int, default=10000, help="H4: 10000=~6.4y | H1: 35000=~5.5y")

    p_gen = sub.add_parser("generate-sample-data", parents=[common])
    p_gen.add_argument("--data-dir", type=Path, default=base_dir / "data")
    p_gen.add_argument("--years", type=float, default=5.0)
    p_gen.add_argument("--seed", type=int, default=42)

    p_bt = sub.add_parser("backtest", parents=[common])
    p_bt.add_argument("--data-dir", type=Path, default=base_dir / "data")
    p_bt.add_argument("--oos-split", type=float, default=0.6)

    p_res = sub.add_parser("research", parents=[common])
    p_res.add_argument("--data-dir", type=Path, default=base_dir / "data")
    p_res.add_argument("--oos-split", type=float, default=0.6)
    p_res.add_argument("--out", type=Path, default=base_dir / "logs" / "research_report.txt")

    args = parser.parse_args(argv)
    cfg = load_config(env_file=getattr(args, "env", None), overrides=_build_overrides(args), base_dir=base_dir)

    if args.command == "run":
        return cmd_run(cfg)
    if args.command == "status":
        return cmd_status(cfg)
    if args.command == "check-mt5":
        return cmd_check_mt5(cfg)
    if args.command == "export-mt5-multi":
        return cmd_export_multi(cfg, args.data_dir, args.bars)
    if args.command == "generate-sample-data":
        for idx, sym in enumerate(cfg.symbols):
            bars = generate_synthetic_trend_bars(sym, years=args.years, seed=args.seed + idx * 17, timeframe=cfg.timeframe)
            out_p = args.data_dir / f"{sym.lower()}_{cfg.timeframe.lower()}.csv"
            save_candles_csv(bars, out_p)
            print(f"Generated {len(bars)} synthetic {cfg.timeframe} bars for {sym} -> {out_p}")
        return 0
    if args.command == "backtest":
        return cmd_backtest(cfg, args.data_dir, args.oos_split)
    if args.command == "research":
        return cmd_research(cfg, args.data_dir, args.oos_split, args.out)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
