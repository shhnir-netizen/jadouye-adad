"""Configuration, strategy presets, risk profiles, and safety locks."""

from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional

from models import ExecutionMode, RiskProfileName, StrategyMode

LIVE_ACK_PHRASE = "I_ACCEPT_REAL_MONEY_RISK"


@dataclass(frozen=True)
class RiskProfile:
    name: RiskProfileName
    risk_per_trade_pct: float
    max_daily_loss_pct: float
    max_weekly_drawdown_pct: float
    max_trades_per_day: int
    max_consecutive_losses: int
    cooldown_trading_days: int


RISK_PROFILES: Dict[RiskProfileName, RiskProfile] = {
    RiskProfileName.CONSERVATIVE: RiskProfile(
        name=RiskProfileName.CONSERVATIVE,
        risk_per_trade_pct=0.25,
        max_daily_loss_pct=1.00,
        max_weekly_drawdown_pct=3.00,
        max_trades_per_day=4,
        max_consecutive_losses=6,
        cooldown_trading_days=2,
    ),
    RiskProfileName.STANDARD: RiskProfile(
        name=RiskProfileName.STANDARD,
        risk_per_trade_pct=0.50,
        max_daily_loss_pct=1.50,
        max_weekly_drawdown_pct=4.00,
        max_trades_per_day=4,
        max_consecutive_losses=6,
        cooldown_trading_days=2,
    ),
    RiskProfileName.MODERATE: RiskProfile(
        name=RiskProfileName.MODERATE,
        risk_per_trade_pct=1.00,
        max_daily_loss_pct=2.50,
        max_weekly_drawdown_pct=6.00,
        max_trades_per_day=4,
        max_consecutive_losses=6,
        cooldown_trading_days=2,
    ),
}


@dataclass(frozen=True)
class StrategyPreset:
    name: StrategyMode
    donchian_entry_len: int = 20
    donchian_exit_len: int = 10
    ema_fast_len: int = 20
    ema_slow_len: int = 50
    ema_trend_len: int = 200
    adx_min: float = 20.0
    tsmom_lookback: int = 120
    tsmom_z_min: float = 0.5
    bb_len: int = 20
    bb_std: float = 2.0
    bb_squeeze_pct: float = 0.35
    sl_atr_mult: float = 2.5
    tp_atr_mult: float = 0.0  # 0 = uncapped trailing exit
    trail_atr_mult: float = 3.0
    use_trend_filter: bool = True
    use_donchian_exit: bool = False


STRATEGY_PRESETS: Dict[StrategyMode, StrategyPreset] = {
    StrategyMode.DONCHIAN_ATR: StrategyPreset(
        name=StrategyMode.DONCHIAN_ATR,
        donchian_entry_len=20,
        donchian_exit_len=10,
        ema_trend_len=200,
        sl_atr_mult=2.5,
        tp_atr_mult=0.0,
        trail_atr_mult=3.0,
        use_trend_filter=True,
        use_donchian_exit=True,
    ),
    StrategyMode.EMA_PULLBACK: StrategyPreset(
        name=StrategyMode.EMA_PULLBACK,
        ema_fast_len=20,
        ema_slow_len=50,
        ema_trend_len=200,
        adx_min=20.0,
        sl_atr_mult=2.0,
        tp_atr_mult=5.0,  # Fixed 2.5R reward-to-risk
        trail_atr_mult=0.0,
        use_trend_filter=True,
        use_donchian_exit=False,
    ),
    StrategyMode.TSMOM_VOL: StrategyPreset(
        name=StrategyMode.TSMOM_VOL,
        tsmom_lookback=120,  # ~20 trading days on H4
        tsmom_z_min=0.5,
        sl_atr_mult=3.0,
        tp_atr_mult=0.0,
        trail_atr_mult=3.0,
        use_trend_filter=False,
        use_donchian_exit=False,
    ),
    StrategyMode.BOLLINGER_BREAK: StrategyPreset(
        name=StrategyMode.BOLLINGER_BREAK,
        bb_len=20,
        bb_std=2.0,
        bb_squeeze_pct=0.35,
        ema_trend_len=100,
        sl_atr_mult=2.0,
        tp_atr_mult=0.0,
        trail_atr_mult=2.5,
        use_trend_filter=True,
        use_donchian_exit=False,
    ),
}


@dataclass(frozen=True)
class BotConfig:
    execution_mode: ExecutionMode
    live_trading_ack: str
    strategy_mode: StrategyMode
    preset: StrategyPreset
    risk_profile: RiskProfile
    symbols: List[str]
    timeframe: str
    magic_number: int
    max_open_positions: int
    max_spread_to_atr_ratio: float
    max_slippage_points: int
    commission_pips_roundturn: float
    friday_cutoff_hour_utc: int
    mt5_terminal_path: str
    mt5_login: Optional[int]
    mt5_password: str
    mt5_server: str
    mt5_server_utc_offset: str
    poll_interval_seconds: int
    db_path: Path
    log_dir: Path
    kill_switch_file: Path
    flatten_file: Path
    lock_file: Path
    paper_initial_equity: float
    paper_account_currency: str
    paper_slippage_pips: float
    telegram_bot_token: str
    telegram_chat_id: str

    def replace_preset(self, **kwargs: object) -> "BotConfig":
        new_preset = dataclasses.replace(self.preset, **kwargs)
        return dataclasses.replace(self, preset=new_preset)

    def replace_mode(self, mode: StrategyMode, **preset_kwargs: object) -> "BotConfig":
        base_p = STRATEGY_PRESETS[mode]
        new_p = dataclasses.replace(base_p, **preset_kwargs) if preset_kwargs else base_p
        return dataclasses.replace(self, strategy_mode=mode, preset=new_p)

    def replace_risk(self, **kwargs: object) -> "BotConfig":
        new_rp = dataclasses.replace(self.risk_profile, **kwargs)
        return dataclasses.replace(self, risk_profile=new_rp)

    def validate(self) -> None:
        if self.execution_mode == ExecutionMode.LIVE and self.live_trading_ack != LIVE_ACK_PHRASE:
            raise ValueError(
                f"SAFETY BLOCK: EXECUTION_MODE=live requires LIVE_TRADING_ACK={LIVE_ACK_PHRASE}."
            )
        if self.timeframe not in ("H1", "H4"):
            raise ValueError(f"Unsupported TIMEFRAME={self.timeframe}; expected H1 or H4.")
        if not self.symbols:
            raise ValueError("SYMBOLS must list at least one instrument.")
        if not (0.01 <= self.risk_profile.risk_per_trade_pct <= 2.0):
            raise ValueError("risk_per_trade_pct must be within [0.01, 2.0].")
        if not (0.1 <= self.risk_profile.max_daily_loss_pct <= 10.0):
            raise ValueError("max_daily_loss_pct must be within [0.1, 10.0].")
        if self.max_open_positions < 1:
            raise ValueError("max_open_positions must be >= 1.")
        if self.preset.sl_atr_mult <= 0:
            raise ValueError("sl_atr_mult must be > 0.")
        if not (0.0 < self.max_spread_to_atr_ratio <= 0.5):
            raise ValueError("max_spread_to_atr_ratio must be in (0, 0.5].")
        if self.mt5_server_utc_offset.lower() != "auto":
            val = float(self.mt5_server_utc_offset)
            if not (-12 <= val <= 14):
                raise ValueError("MT5_SERVER_UTC_OFFSET must be 'auto' or in [-12, 14].")


def parse_dotenv(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key] = val
    return values


def _resolve_path(raw: str, base_dir: Path) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else (base_dir / p)


def load_config(
    env_file: Optional[Path] = None,
    overrides: Optional[Mapping[str, str]] = None,
    base_dir: Optional[Path] = None,
) -> BotConfig:
    root = base_dir or Path(__file__).resolve().parent
    merged: Dict[str, str] = {}
    dotenv_path = env_file or (root / ".env")
    merged.update(parse_dotenv(dotenv_path))
    for k, v in os.environ.items():
        if v != "":
            merged[k] = v
    if overrides:
        for k, v in overrides.items():
            merged[k] = v

    def get_str(key: str, default: str) -> str:
        val = merged.get(key)
        return default if val is None or val.strip() == "" else val.strip()

    def get_float(key: str, default: float) -> float:
        raw = merged.get(key)
        return default if raw is None or raw.strip() == "" else float(raw.strip())

    def get_int(key: str, default: int) -> int:
        raw = merged.get(key)
        return default if raw is None or raw.strip() == "" else int(raw.strip())

    def get_bool(key: str, default: bool) -> bool:
        raw = merged.get(key)
        if raw is None or raw.strip() == "":
            return default
        return raw.strip().lower() in ("1", "true", "yes", "on")

    exec_mode = ExecutionMode(get_str("EXECUTION_MODE", "paper").lower())
    strat_mode = StrategyMode(get_str("STRATEGY_MODE", "donchian_atr").lower())
    rp_name = RiskProfileName(get_str("RISK_PROFILE", "conservative").lower())

    bp = STRATEGY_PRESETS[strat_mode]
    preset = StrategyPreset(
        name=strat_mode,
        donchian_entry_len=get_int("DONCHIAN_ENTRY_LEN", bp.donchian_entry_len),
        donchian_exit_len=get_int("DONCHIAN_EXIT_LEN", bp.donchian_exit_len),
        ema_fast_len=get_int("EMA_FAST_LEN", bp.ema_fast_len),
        ema_slow_len=get_int("EMA_SLOW_LEN", bp.ema_slow_len),
        ema_trend_len=get_int("EMA_TREND_LEN", bp.ema_trend_len),
        adx_min=get_float("ADX_MIN", bp.adx_min),
        tsmom_lookback=get_int("TSMOM_LOOKBACK", bp.tsmom_lookback),
        tsmom_z_min=get_float("TSMOM_Z_MIN", bp.tsmom_z_min),
        bb_len=get_int("BB_LEN", bp.bb_len),
        bb_std=get_float("BB_STD", bp.bb_std),
        bb_squeeze_pct=get_float("BB_SQUEEZE_PCT", bp.bb_squeeze_pct),
        sl_atr_mult=get_float("SL_ATR_MULT", bp.sl_atr_mult),
        tp_atr_mult=get_float("TP_ATR_MULT", bp.tp_atr_mult),
        trail_atr_mult=get_float("TRAIL_ATR_MULT", bp.trail_atr_mult),
        use_trend_filter=get_bool("USE_TREND_FILTER", bp.use_trend_filter),
        use_donchian_exit=bp.use_donchian_exit,
    )

    br = RISK_PROFILES[rp_name]
    risk_profile = RiskProfile(
        name=rp_name,
        risk_per_trade_pct=get_float("RISK_PER_TRADE_PCT", br.risk_per_trade_pct),
        max_daily_loss_pct=get_float("MAX_DAILY_LOSS_PCT", br.max_daily_loss_pct),
        max_weekly_drawdown_pct=get_float("MAX_WEEKLY_DRAWDOWN_PCT", br.max_weekly_drawdown_pct),
        max_trades_per_day=get_int("MAX_TRADES_PER_DAY", br.max_trades_per_day),
        max_consecutive_losses=get_int("MAX_CONSECUTIVE_LOSSES", br.max_consecutive_losses),
        cooldown_trading_days=get_int("COOLDOWN_TRADING_DAYS", br.cooldown_trading_days),
    )

    raw_syms = get_str("SYMBOLS", "EURUSD,GBPUSD,USDJPY,XAUUSD")
    symbols = [s.strip() for s in raw_syms.split(",") if s.strip()]
    login_raw = merged.get("MT5_LOGIN", "").strip()
    db_path = _resolve_path(get_str("DB_PATH", "data/trend_bot_state.db"), root)

    cfg = BotConfig(
        execution_mode=exec_mode,
        live_trading_ack=merged.get("LIVE_TRADING_ACK", "").strip(),
        strategy_mode=strat_mode,
        preset=preset,
        risk_profile=risk_profile,
        symbols=symbols,
        timeframe=get_str("TIMEFRAME", "H4").upper(),
        magic_number=get_int("MAGIC_NUMBER", 27022027),
        max_open_positions=get_int("MAX_OPEN_POSITIONS", 3),
        max_spread_to_atr_ratio=get_float("MAX_SPREAD_TO_ATR_RATIO", 0.10),
        max_slippage_points=get_int("MAX_SLIPPAGE_POINTS", 25),
        commission_pips_roundturn=get_float("COMMISSION_PIPS_ROUNDTURN", 0.5),
        friday_cutoff_hour_utc=get_int("FRIDAY_CUTOFF_HOUR_UTC", 20),
        mt5_terminal_path=get_str("MT5_TERMINAL_PATH", ""),
        mt5_login=int(login_raw) if login_raw else None,
        mt5_password=merged.get("MT5_PASSWORD", ""),
        mt5_server=get_str("MT5_SERVER", ""),
        mt5_server_utc_offset=get_str("MT5_SERVER_UTC_OFFSET", "auto"),
        poll_interval_seconds=get_int("POLL_INTERVAL_SECONDS", 30),
        db_path=db_path,
        log_dir=_resolve_path(get_str("LOG_DIR", "logs"), root),
        kill_switch_file=_resolve_path(get_str("KILL_SWITCH_FILE", "STOP_TRADING"), root),
        flatten_file=_resolve_path(get_str("FLATTEN_FILE", "FLATTEN_ALL"), root),
        lock_file=db_path.parent / "trend_bot.lock",
        paper_initial_equity=get_float("PAPER_INITIAL_EQUITY", 10000.0),
        paper_account_currency=get_str("PAPER_ACCOUNT_CURRENCY", "USD"),
        paper_slippage_pips=get_float("PAPER_SLIPPAGE_PIPS", 0.15),
        telegram_bot_token=get_str("TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=get_str("TELEGRAM_CHAT_ID", ""),
    )
    cfg.validate()
    return cfg
