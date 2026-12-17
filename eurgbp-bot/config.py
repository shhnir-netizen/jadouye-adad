"""Configuration loader, risk profiles, strategy presets, and safety locks."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Mapping, Optional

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
        max_daily_loss_pct=0.50,
        max_weekly_drawdown_pct=1.50,
        max_trades_per_day=1,
        max_consecutive_losses=2,
        cooldown_trading_days=5,
    ),
    RiskProfileName.STANDARD: RiskProfile(
        name=RiskProfileName.STANDARD,
        risk_per_trade_pct=0.50,
        max_daily_loss_pct=1.00,
        max_weekly_drawdown_pct=2.50,
        max_trades_per_day=1,
        max_consecutive_losses=2,
        cooldown_trading_days=5,
    ),
    RiskProfileName.MODERATE: RiskProfile(
        name=RiskProfileName.MODERATE,
        risk_per_trade_pct=1.00,
        max_daily_loss_pct=1.50,
        max_weekly_drawdown_pct=4.00,
        max_trades_per_day=1,
        max_consecutive_losses=2,
        cooldown_trading_days=5,
    ),
}


@dataclass(frozen=True)
class StrategyPreset:
    name: StrategyMode
    min_tp_pips: float
    tp_atr_mult: float
    sl_tp_ratio: float
    max_bars_held: int
    require_sma_distance: bool
    fixed_tp_pips: float = 0.0
    fixed_sl_pips: float = 0.0
    require_rejection_candle: bool = False
    use_calibrated_weights: bool = False
    timeframe: str = "M15"
    all_weekday_hours: bool = False
    default_max_trades_per_day: Optional[int] = None
    rsi2_threshold: float = 5.0
    # Optional preset-level defaults for quantitative thresholds
    default_adx_h4_max: float = 20.0
    default_ema50_slope_atr_max: float = 0.35
    default_atr_ratio_min: float = 0.60
    default_atr_ratio_max: float = 1.35
    default_score_threshold: int = 85
    default_zscore_threshold: float = 2.0
    default_rsi_oversold: float = 30.0
    default_rsi_overbought: float = 70.0
    default_er_max: float = 0.30
    default_range_pos_low: float = 0.25
    default_range_pos_high: float = 0.75
    default_rejection_wick_body_ratio: float = 1.5


STRATEGY_PRESETS: Dict[StrategyMode, StrategyPreset] = {
    StrategyMode.MODE_A: StrategyPreset(
        name=StrategyMode.MODE_A,
        min_tp_pips=12.0,
        tp_atr_mult=1.2,
        sl_tp_ratio=2.0,
        max_bars_held=16,  # 4 hours on M15
        require_sma_distance=True,
    ),
    StrategyMode.MODE_B: StrategyPreset(
        name=StrategyMode.MODE_B,
        min_tp_pips=15.0,
        tp_atr_mult=1.5,
        sl_tp_ratio=1.0,
        max_bars_held=20,  # 5 hours on M15
        require_sma_distance=False,
    ),
    # Data-calibrated on 50,000 real EUR/GBP M15 bars (Dec 2024 - Dec 2026)
    # Verified via official causal backtest.py (next-bar-open, bid/ask, SL-before-TP):
    #   def (cooldown 5d/2L): 99T, 56.6% WR, PF 1.28, DD 1.84%, IS PF 1.17 / OOS PF 1.50
    #   nocd (~0.9-1.0p):    126T, 56.4% WR, PF 1.33, DD 1.70%, IS PF 1.35 / OOS PF 1.28
    #   nc08 (0.8p cost):    126T, 57.9% WR, PF 1.38, DD 1.63%, IS PF 1.39 / OOS PF 1.34
    StrategyMode.CALIBRATED: StrategyPreset(
        name=StrategyMode.CALIBRATED,
        min_tp_pips=15.0,
        tp_atr_mult=1.0,
        sl_tp_ratio=1.0,
        max_bars_held=24,  # 6 hours on M15
        require_sma_distance=False,
        fixed_tp_pips=15.0,
        fixed_sl_pips=15.0,
        require_rejection_candle=True,
        use_calibrated_weights=True,
        default_adx_h4_max=25.0,
        default_ema50_slope_atr_max=0.50,
        default_atr_ratio_min=0.55,
        default_atr_ratio_max=1.50,
        default_score_threshold=70,
        default_zscore_threshold=2.0,
        default_rsi_oversold=35.0,
        default_rsi_overbought=65.0,
        default_er_max=0.45,
        default_range_pos_low=0.30,
        default_range_pos_high=0.70,
        default_rejection_wick_body_ratio=1.2,
    ),
    # G5_adx25_w1.2_15/25_b20: IS +1.16p (PF 1.25), OOS +1.82p (PF 1.65) after 0.8p cost
    StrategyMode.CALIBRATED_WIDE: StrategyPreset(
        name=StrategyMode.CALIBRATED_WIDE,
        min_tp_pips=15.0,
        tp_atr_mult=1.0,
        sl_tp_ratio=25.0 / 15.0,
        max_bars_held=20,  # 5 hours on M15
        require_sma_distance=False,
        fixed_tp_pips=15.0,
        fixed_sl_pips=25.0,
        require_rejection_candle=True,
        use_calibrated_weights=True,
        default_adx_h4_max=25.0,
        default_ema50_slope_atr_max=0.50,
        default_atr_ratio_min=0.55,
        default_atr_ratio_max=1.50,
        default_score_threshold=70,
        default_zscore_threshold=2.0,
        default_rsi_oversold=35.0,
        default_rsi_overbought=65.0,
        default_er_max=0.45,
        default_range_pos_low=0.30,
        default_range_pos_high=0.70,
        default_rejection_wick_body_ratio=1.2,
    ),
    # Experimental H1 Z+RSI Mean Reversion (official causal backtest.py on 50k real M15 bars):
    #   def (cooldown 5d/2L): 192T, 51.6% WR, PF 0.99, DD 2.53%, IS PF 1.11 / OOS PF 0.72
    #   nocd (~0.9-1.0p):    351T, 51.9% WR, PF 1.04, DD 3.03%, IS PF 1.06 / OOS PF 1.02 (thin edge!)
    #   nc08 (0.8p cost):    351T, 52.4% WR, PF 1.06, DD 2.89%, IS PF 1.08 / OOS PF 1.04
    StrategyMode.H1_MR: StrategyPreset(
        name=StrategyMode.H1_MR,
        min_tp_pips=25.0,
        tp_atr_mult=1.0,
        sl_tp_ratio=1.0,
        max_bars_held=24,  # 24 H1 bars
        require_sma_distance=False,
        fixed_tp_pips=25.0,
        fixed_sl_pips=25.0,
        timeframe="H1",
        all_weekday_hours=True,
        default_max_trades_per_day=4,
        default_zscore_threshold=2.0,
        default_rsi_oversold=35.0,
        default_rsi_overbought=65.0,
    ),
    # Experimental H1 RSI(2)<5 (official causal backtest.py on 50k real M15 bars — REJECTED / OOS NEGATIVE):
    #   def (cooldown 5d/2L): 219T, 48.9% WR, PF 1.05, DD 3.45%, IS PF 1.15 / OOS PF 0.89
    #   nocd (~0.9-1.0p):    528T, 50.6% WR, PF 0.98, DD 5.81%, IS PF 1.03 / OOS PF 0.88
    #   nc08 (0.8p cost):    528T, 50.6% WR, PF 1.00, DD 5.55%, IS PF 1.04 / OOS PF 0.90
    StrategyMode.H1_RSI2: StrategyPreset(
        name=StrategyMode.H1_RSI2,
        min_tp_pips=20.0,
        tp_atr_mult=1.0,
        sl_tp_ratio=1.0,
        max_bars_held=24,  # 24 H1 bars
        require_sma_distance=False,
        fixed_tp_pips=20.0,
        fixed_sl_pips=20.0,
        timeframe="H1",
        all_weekday_hours=True,
        default_max_trades_per_day=4,
        rsi2_threshold=5.0,
    ),
}


@dataclass(frozen=True)
class BotConfig:
    execution_mode: ExecutionMode
    live_trading_ack: str
    strategy_mode: StrategyMode
    strategy_preset: StrategyPreset
    risk_profile: RiskProfile

    symbol: str = "EURGBP"
    gbpusd_symbol: str = "GBPUSD"
    magic_number: int = 26012026
    session_start_hour_utc: int = 7
    session_end_hour_utc: int = 16
    friday_cutoff_hour_utc: int = 16

    commission_pips_roundturn: float = 0.5
    max_cost_to_tp_ratio: float = 0.08
    max_spread_pips: float = 1.2
    max_slippage_points: int = 15

    adx_h4_max: float = 20.0
    ema50_slope_atr_max: float = 0.35
    atr_ratio_min: float = 0.60
    atr_ratio_max: float = 1.35
    score_threshold: int = 85
    zscore_threshold: float = 2.0
    rsi_oversold: float = 30.0
    rsi_overbought: float = 70.0
    er_max: float = 0.30
    range_pos_low: float = 0.25
    range_pos_high: float = 0.75
    rejection_wick_body_ratio: float = 1.5

    calendar_path: Path = Path("data/economic_calendar.json")
    news_blackout_minutes: int = 60
    news_filter_fail_closed: bool = False

    mt5_terminal_path: str = ""
    mt5_login: Optional[int] = None
    mt5_password: str = ""
    mt5_server: str = ""
    mt5_server_utc_offset: str = "auto"

    poll_interval_seconds: int = 10
    db_path: Path = Path("data/bot_state.db")
    log_dir: Path = Path("logs")
    lock_file: Path = Path("data/bot.lock")
    kill_switch_file: Path = Path("STOP_TRADING")
    flatten_file: Path = Path("FLATTEN_ALL")

    paper_initial_equity: float = 10000.0
    paper_account_currency: str = "USD"
    paper_fixed_spread_pips: float = 0.3
    paper_slippage_pips: float = 0.1

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    def validate(self) -> None:
        if self.execution_mode == ExecutionMode.LIVE:
            if self.live_trading_ack != LIVE_ACK_PHRASE:
                raise ValueError(
                    "SAFETY BLOCK: EXECUTION_MODE=live requires "
                    f"LIVE_TRADING_ACK={LIVE_ACK_PHRASE}."
                )

        if not (0.01 <= self.risk_profile.risk_per_trade_pct <= 2.0):
            raise ValueError(
                f"risk_per_trade_pct={self.risk_profile.risk_per_trade_pct} "
                "is outside safe bounds [0.01, 2.0]."
            )
        if not (0.1 <= self.risk_profile.max_daily_loss_pct <= 5.0):
            raise ValueError("max_daily_loss_pct must be within [0.1, 5.0].")
        if self.risk_profile.max_trades_per_day < 1:
            raise ValueError("max_trades_per_day must be >= 1.")
        if self.risk_profile.max_consecutive_losses < 1:
            raise ValueError("max_consecutive_losses must be >= 1.")
        if self.risk_profile.cooldown_trading_days < 0:
            raise ValueError("cooldown_trading_days must be >= 0.")

        if not (0 <= self.session_start_hour_utc < self.session_end_hour_utc <= 23):
            raise ValueError("Invalid UTC session hours.")
        if not (0 < self.max_cost_to_tp_ratio <= 0.25):
            raise ValueError("max_cost_to_tp_ratio must be in (0, 0.25].")
        if self.max_spread_pips <= 0:
            raise ValueError("max_spread_pips must be positive.")
        if self.score_threshold < 50 or self.score_threshold > 100:
            raise ValueError("score_threshold must be between 50 and 100.")
        if self.mt5_server_utc_offset.lower() != "auto":
            try:
                off = float(self.mt5_server_utc_offset)
                if not (-12 <= off <= 14):
                    raise ValueError("offset out of range")
            except ValueError as exc:
                raise ValueError(
                    "MT5_SERVER_UTC_OFFSET must be 'auto' or hours in [-12, 14]."
                ) from exc


def parse_dotenv(path: Path) -> Dict[str, str]:
    """Minimal dependency-free .env parser."""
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


def _get(env: Mapping[str, str], key: str, default: str = "") -> str:
    val = env.get(key)
    if val is None or val == "":
        return default
    return val.strip()


def _get_bool(env: Mapping[str, str], key: str, default: bool = False) -> bool:
    raw = _get(env, key, "").lower()
    if raw == "":
        return default
    return raw in ("1", "true", "yes", "on")


def _get_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = _get(env, key, "")
    return default if raw == "" else float(raw)


def _get_int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = _get(env, key, "")
    return default if raw == "" else int(raw)


def load_config(
    env_file: Optional[Path] = None,
    overrides: Optional[Mapping[str, str]] = None,
    base_dir: Optional[Path] = None,
) -> BotConfig:
    """Load and validate BotConfig from .env + process env + explicit overrides."""
    root = base_dir or Path.cwd()
    merged: Dict[str, str] = {}
    if env_file is not None:
        merged.update(parse_dotenv(env_file))
    elif (root / ".env").exists():
        merged.update(parse_dotenv(root / ".env"))
    for k, v in os.environ.items():
        if v != "":
            merged[k] = v
    if overrides:
        for k, v in overrides.items():
            if v is not None and v != "":
                merged[k] = str(v)

    exec_mode = ExecutionMode(_get(merged, "EXECUTION_MODE", "paper").lower())
    strat_mode = StrategyMode(_get(merged, "STRATEGY_MODE", "mode_a").lower())
    preset = STRATEGY_PRESETS[strat_mode]
    profile_name = RiskProfileName(_get(merged, "RISK_PROFILE", "standard").lower())

    base_risk = RISK_PROFILES[profile_name]
    risk_profile = RiskProfile(
        name=profile_name,
        risk_per_trade_pct=_get_float(merged, "RISK_PER_TRADE_PCT", base_risk.risk_per_trade_pct),
        max_daily_loss_pct=_get_float(merged, "MAX_DAILY_LOSS_PCT", base_risk.max_daily_loss_pct),
        max_weekly_drawdown_pct=_get_float(
            merged, "MAX_WEEKLY_DRAWDOWN_PCT", base_risk.max_weekly_drawdown_pct
        ),
        max_trades_per_day=_get_int(
            merged,
            "MAX_TRADES_PER_DAY",
            preset.default_max_trades_per_day
            if preset.default_max_trades_per_day is not None
            else base_risk.max_trades_per_day,
        ),
        max_consecutive_losses=_get_int(
            merged, "MAX_CONSECUTIVE_LOSSES", base_risk.max_consecutive_losses
        ),
        cooldown_trading_days=_get_int(
            merged, "COOLDOWN_TRADING_DAYS", base_risk.cooldown_trading_days
        ),
    )

    mt5_login_raw = _get(merged, "MT5_LOGIN", "")
    mt5_login = int(mt5_login_raw) if mt5_login_raw else None

    def _resolve(rel_or_abs: str) -> Path:
        p = Path(rel_or_abs)
        return p if p.is_absolute() else (root / p)

    cfg = BotConfig(
        execution_mode=exec_mode,
        live_trading_ack=_get(merged, "LIVE_TRADING_ACK", ""),
        strategy_mode=strat_mode,
        strategy_preset=STRATEGY_PRESETS[strat_mode],
        risk_profile=risk_profile,
        symbol=_get(merged, "SYMBOL", "EURGBP"),
        gbpusd_symbol=_get(merged, "GBPUSD_SYMBOL", "GBPUSD"),
        magic_number=_get_int(merged, "MAGIC_NUMBER", 26012026),
        session_start_hour_utc=_get_int(merged, "SESSION_START_HOUR_UTC", 7),
        session_end_hour_utc=_get_int(merged, "SESSION_END_HOUR_UTC", 16),
        friday_cutoff_hour_utc=_get_int(merged, "FRIDAY_CUTOFF_HOUR_UTC", 16),
        commission_pips_roundturn=_get_float(merged, "COMMISSION_PIPS_ROUNDTURN", 0.5),
        max_cost_to_tp_ratio=_get_float(merged, "MAX_COST_TO_TP_RATIO", 0.08),
        max_spread_pips=_get_float(merged, "MAX_SPREAD_PIPS", 1.2),
        max_slippage_points=_get_int(merged, "MAX_SLIPPAGE_POINTS", 15),
        adx_h4_max=_get_float(merged, "ADX_H4_MAX", preset.default_adx_h4_max),
        ema50_slope_atr_max=_get_float(merged, "EMA50_SLOPE_ATR_MAX", preset.default_ema50_slope_atr_max),
        atr_ratio_min=_get_float(merged, "ATR_RATIO_MIN", preset.default_atr_ratio_min),
        atr_ratio_max=_get_float(merged, "ATR_RATIO_MAX", preset.default_atr_ratio_max),
        score_threshold=_get_int(merged, "SCORE_THRESHOLD", preset.default_score_threshold),
        zscore_threshold=_get_float(merged, "ZSCORE_THRESHOLD", preset.default_zscore_threshold),
        rsi_oversold=_get_float(merged, "RSI_OVERSOLD", preset.default_rsi_oversold),
        rsi_overbought=_get_float(merged, "RSI_OVERBOUGHT", preset.default_rsi_overbought),
        er_max=_get_float(merged, "ER_MAX", preset.default_er_max),
        range_pos_low=_get_float(merged, "RANGE_POS_LOW", preset.default_range_pos_low),
        range_pos_high=_get_float(merged, "RANGE_POS_HIGH", preset.default_range_pos_high),
        rejection_wick_body_ratio=_get_float(
            merged, "REJECTION_WICK_BODY_RATIO", preset.default_rejection_wick_body_ratio
        ),
        calendar_path=_resolve(_get(merged, "CALENDAR_PATH", "data/economic_calendar.json")),
        news_blackout_minutes=_get_int(merged, "NEWS_BLACKOUT_MINUTES", 60),
        news_filter_fail_closed=_get_bool(merged, "NEWS_FILTER_FAIL_CLOSED", False),
        mt5_terminal_path=_get(merged, "MT5_TERMINAL_PATH", ""),
        mt5_login=mt5_login,
        mt5_password=_get(merged, "MT5_PASSWORD", ""),
        mt5_server=_get(merged, "MT5_SERVER", ""),
        mt5_server_utc_offset=_get(merged, "MT5_SERVER_UTC_OFFSET", "auto"),
        poll_interval_seconds=_get_int(merged, "POLL_INTERVAL_SECONDS", 10),
        db_path=_resolve(_get(merged, "DB_PATH", "data/bot_state.db")),
        log_dir=_resolve(_get(merged, "LOG_DIR", "logs")),
        lock_file=_resolve(_get(merged, "LOCK_FILE", "data/bot.lock")),
        kill_switch_file=_resolve(_get(merged, "KILL_SWITCH_FILE", "STOP_TRADING")),
        flatten_file=_resolve(_get(merged, "FLATTEN_FILE", "FLATTEN_ALL")),
        paper_initial_equity=_get_float(merged, "PAPER_INITIAL_EQUITY", 10000.0),
        paper_account_currency=_get(merged, "PAPER_ACCOUNT_CURRENCY", "USD"),
        paper_fixed_spread_pips=_get_float(merged, "PAPER_FIXED_SPREAD_PIPS", 0.3),
        paper_slippage_pips=_get_float(merged, "PAPER_SLIPPAGE_PIPS", 0.1),
        telegram_bot_token=_get(merged, "TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=_get(merged, "TELEGRAM_CHAT_ID", ""),
    )
    cfg.validate()
    return cfg
