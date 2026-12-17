"""EUR/GBP Z-Regime Mean Reversion Strategy (zero look-ahead, closed bars only)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence

from config import BotConfig
from indicators import (
    adx_series,
    atr_series,
    efficiency_ratio_series,
    ema_series,
    range_position,
    rsi_series,
    sma_series,
    zscore_series,
)
from models import Candle, Side, StrategyMode, StrategySignal
from news_filter import NewsFilter

MIN_M15_BARS = 80
MIN_H1_BARS = 60
MIN_H4_BARS = 60


def evaluate_h1_signal(
    cfg: BotConfig,
    h1_closed: Sequence[Candle],
    pip_size: float,
    spread_pips: float,
    news_filter: Optional[NewsFilter] = None,
    now_utc: Optional[datetime] = None,
) -> StrategySignal:
    """Evaluate the latest CLOSED H1 candle for H1_MR (D1) or H1_RSI2 (D6)."""
    if len(h1_closed) < MIN_H1_BARS:
        bar_ts = h1_closed[-1].timestamp if h1_closed else datetime.now(timezone.utc)
        return StrategySignal(
            bar_time=bar_ts,
            allowed=False,
            side=None,
            score_buy=0,
            score_sell=0,
            kill_switch_reasons=[f"insufficient_bars(h1={len(h1_closed)}/{MIN_H1_BARS})"],
        )

    last_bar = h1_closed[-1]
    decision_time = (now_utc or (last_bar.timestamp + timedelta(hours=1))).astimezone(timezone.utc)
    preset = cfg.strategy_preset
    reasons: List[str] = []

    weekday = decision_time.weekday()
    hour = decision_time.hour
    if weekday >= 5:
        reasons.append("weekend_closed")
    elif weekday == 4 and hour >= cfg.friday_cutoff_hour_utc:
        reasons.append(f"friday_cutoff({hour:02d}:00 UTC)")

    if news_filter is not None:
        blocked, news_reason = news_filter.is_blocked(decision_time)
        if blocked:
            reasons.append(news_reason)

    if spread_pips > cfg.max_spread_pips:
        reasons.append(f"spread_too_wide({spread_pips:.2f}>{cfg.max_spread_pips:.2f})")

    tp_pips = preset.fixed_tp_pips if preset.fixed_tp_pips > 0 else preset.min_tp_pips
    sl_pips = preset.fixed_sl_pips if preset.fixed_sl_pips > 0 else tp_pips * preset.sl_tp_ratio
    total_cost_pips = spread_pips + cfg.commission_pips_roundturn
    cost_ratio = total_cost_pips / tp_pips if tp_pips > 0 else 1.0
    if cost_ratio > cfg.max_cost_to_tp_ratio:
        reasons.append(
            f"cost_ratio_too_high({cost_ratio:.3f}>{cfg.max_cost_to_tp_ratio:.3f}; cost={total_cost_pips:.2f}p, tp={tp_pips:.1f}p)"
        )

    closes = [c.close for c in h1_closed]
    side: Optional[Side] = None
    score_buy = 0
    score_sell = 0
    metrics: Dict[str, float] = {
        "spread_pips": round(spread_pips, 2),
        "total_cost_pips": round(total_cost_pips, 2),
        "cost_ratio": round(cost_ratio, 4),
    }
    note = ""

    if cfg.strategy_mode == StrategyMode.H1_RSI2:
        r2 = rsi_series(closes, 2)[-1]
        if r2 is None:
            reasons.append("h1_rsi2_not_ready")
        else:
            metrics["rsi2"] = round(r2, 2)
            th = preset.rsi2_threshold
            if r2 <= th:
                score_buy = 100
                if not reasons:
                    side = Side.BUY
                    note = f"H1 RSI2={r2:.1f}<={th:.1f} BUY"
            elif r2 >= (100.0 - th):
                score_sell = 100
                if not reasons:
                    side = Side.SELL
                    note = f"H1 RSI2={r2:.1f}>={100.0-th:.1f} SELL"
    else:
        z_series = zscore_series(closes, 20)
        r_series = rsi_series(closes, 14)
        z_prev, z_now = z_series[-2], z_series[-1]
        r_prev, r_now = r_series[-2], r_series[-1]
        if any(v is None for v in (z_prev, z_now, r_prev, r_now)):
            reasons.append("h1_indicators_not_ready")
        else:
            assert z_prev is not None and z_now is not None and r_prev is not None and r_now is not None
            metrics.update(
                {
                    "z_prev": round(z_prev, 3),
                    "z_now": round(z_now, 3),
                    "rsi_prev": round(r_prev, 2),
                    "rsi_now": round(r_now, 2),
                }
            )
            buy_cond = z_prev <= -cfg.zscore_threshold and min(r_prev, r_now) <= cfg.rsi_oversold
            sell_cond = z_prev >= cfg.zscore_threshold and max(r_prev, r_now) >= cfg.rsi_overbought
            score_buy = 100 if buy_cond else (50 if (z_prev <= -cfg.zscore_threshold or min(r_prev, r_now) <= cfg.rsi_oversold) else 0)
            score_sell = 100 if sell_cond else (50 if (z_prev >= cfg.zscore_threshold or max(r_prev, r_now) >= cfg.rsi_overbought) else 0)
            if not reasons:
                if buy_cond and not sell_cond:
                    side = Side.BUY
                    note = f"H1 MR Z_prev={z_prev:.2f} RSI_min={min(r_prev, r_now):.1f} BUY"
                elif sell_cond and not buy_cond:
                    side = Side.SELL
                    note = f"H1 MR Z_prev={z_prev:.2f} RSI_max={max(r_prev, r_now):.1f} SELL"

    return StrategySignal(
        bar_time=last_bar.timestamp,
        allowed=(len(reasons) == 0 and side is not None),
        side=side,
        score_buy=score_buy,
        score_sell=score_sell,
        kill_switch_reasons=reasons,
        metrics=metrics,
        entry_ref_price=last_bar.close,
        tp_pips=round(tp_pips, 2),
        sl_pips=round(sl_pips, 2),
        max_bars_held=preset.max_bars_held,
        note=note,
    )


def evaluate_signal(
    cfg: BotConfig,
    m15_closed: Sequence[Candle],
    h4_closed: Sequence[Candle],
    pip_size: float,
    spread_pips: float,
    news_filter: Optional[NewsFilter] = None,
    now_utc: Optional[datetime] = None,
) -> StrategySignal:
    """Evaluate the latest CLOSED M15 candle against all Kill-Switches & score rules.

    Callers MUST pass closed candles only (never the currently forming bar).
    """
    if len(m15_closed) < MIN_M15_BARS or len(h4_closed) < MIN_H4_BARS:
        bar_ts = m15_closed[-1].timestamp if m15_closed else datetime.now(timezone.utc)
        return StrategySignal(
            bar_time=bar_ts,
            allowed=False,
            side=None,
            score_buy=0,
            score_sell=0,
            kill_switch_reasons=[
                f"insufficient_bars(m15={len(m15_closed)}/{MIN_M15_BARS}, h4={len(h4_closed)}/{MIN_H4_BARS})"
            ],
        )

    last_bar = m15_closed[-1]
    decision_time = (now_utc or (last_bar.timestamp + timedelta(minutes=15))).astimezone(
        timezone.utc
    )

    reasons: List[str] = []

    # 1. Session & weekday filter (evaluated at decision_time = bar close)
    weekday = decision_time.weekday()
    hour = decision_time.hour
    if weekday >= 5:
        reasons.append("weekend_closed")
    elif not (cfg.session_start_hour_utc <= hour < cfg.session_end_hour_utc):
        reasons.append(
            f"outside_session({hour:02d}:00 UTC not in {cfg.session_start_hour_utc:02d}-{cfg.session_end_hour_utc:02d})"
        )
    elif weekday == 4 and hour >= cfg.friday_cutoff_hour_utc:
        reasons.append(f"friday_cutoff({hour:02d}:00 UTC)")

    # 2. Economic calendar / central bank blackout filter
    if news_filter is not None:
        blocked, news_reason = news_filter.is_blocked(decision_time)
        if blocked:
            reasons.append(news_reason)

    # 3. Spread hard cap
    if spread_pips > cfg.max_spread_pips:
        reasons.append(f"spread_too_wide({spread_pips:.2f}>{cfg.max_spread_pips:.2f})")

    # Compute H4 regime indicators
    h4_closes = [c.close for c in h4_closed]
    h4_adx = adx_series(h4_closed, 14)
    h4_ema50 = ema_series(h4_closes, 50)
    h4_atr14 = atr_series(h4_closed, 14)

    adx_now = h4_adx[-1]
    ema50_now = h4_ema50[-1]
    ema50_prev5 = h4_ema50[-6]
    atr_h4_now = h4_atr14[-1]

    if adx_now is None or ema50_now is None or ema50_prev5 is None or atr_h4_now is None or atr_h4_now <= 0:
        reasons.append("h4_indicators_not_ready")
        return StrategySignal(
            bar_time=last_bar.timestamp,
            allowed=False,
            side=None,
            score_buy=0,
            score_sell=0,
            kill_switch_reasons=reasons,
        )

    ema_slope_norm = abs(ema50_now - ema50_prev5) / atr_h4_now
    if adx_now >= cfg.adx_h4_max:
        reasons.append(f"h4_trend_adx({adx_now:.2f}>={cfg.adx_h4_max:.2f})")
    if ema_slope_norm >= cfg.ema50_slope_atr_max:
        reasons.append(f"h4_ema_slope({ema_slope_norm:.3f}>={cfg.ema50_slope_atr_max:.3f})")

    # Compute M15 indicators
    m15_closes = [c.close for c in m15_closed]
    m15_sma20 = sma_series(m15_closes, 20)
    m15_z = zscore_series(m15_closes, 20)
    m15_rsi = rsi_series(m15_closes, 14)
    m15_atr = atr_series(m15_closed, 14)
    m15_er = efficiency_ratio_series(m15_closes, 20)

    # Filter out None prefix for SMA(50) of ATR(14)
    atr_valid = [v for v in m15_atr if v is not None]
    if len(atr_valid) < 50:
        reasons.append("m15_atr_sma50_not_ready")
        return StrategySignal(
            bar_time=last_bar.timestamp,
            allowed=False,
            side=None,
            score_buy=0,
            score_sell=0,
            kill_switch_reasons=reasons,
        )

    atr_m15_now = atr_valid[-1]
    atr_sma50 = sum(atr_valid[-50:]) / 50.0
    atr_ratio = atr_m15_now / atr_sma50 if atr_sma50 > 0 else 0.0

    if not (cfg.atr_ratio_min <= atr_ratio <= cfg.atr_ratio_max):
        reasons.append(
            f"atr_ratio_out_of_bounds({atr_ratio:.2f} not in [{cfg.atr_ratio_min:.2f},{cfg.atr_ratio_max:.2f}])"
        )

    sma20_now = m15_sma20[-1]
    z_now = m15_z[-1]
    z_prev = m15_z[-2]
    rsi_now = m15_rsi[-1]
    rsi_prev = m15_rsi[-2]
    er_now = m15_er[-1]
    rp_now = range_position(h4_closed, lookback=48, price=last_bar.close)

    if any(v is None for v in (sma20_now, z_now, z_prev, rsi_now, rsi_prev, er_now, rp_now)):
        reasons.append("m15_indicators_not_ready")
        return StrategySignal(
            bar_time=last_bar.timestamp,
            allowed=False,
            side=None,
            score_buy=0,
            score_sell=0,
            kill_switch_reasons=reasons,
        )

    assert sma20_now is not None and z_now is not None and z_prev is not None
    assert rsi_now is not None and rsi_prev is not None and er_now is not None and rp_now is not None

    # Dynamic or calibrated fixed TP & SL
    preset = cfg.strategy_preset
    atr_pips = atr_m15_now / pip_size
    if preset.fixed_tp_pips > 0 and preset.fixed_sl_pips > 0:
        tp_pips = preset.fixed_tp_pips
        sl_pips = preset.fixed_sl_pips
    else:
        tp_pips = max(preset.min_tp_pips, preset.tp_atr_mult * atr_pips)
        sl_pips = tp_pips * preset.sl_tp_ratio

    # Cost-to-TP Kill-Switch
    total_cost_pips = spread_pips + cfg.commission_pips_roundturn
    cost_ratio = total_cost_pips / tp_pips if tp_pips > 0 else 1.0
    if cost_ratio > cfg.max_cost_to_tp_ratio:
        reasons.append(
            f"cost_ratio_too_high({cost_ratio:.3f}>{cfg.max_cost_to_tp_ratio:.3f}; cost={total_cost_pips:.2f}p, tp={tp_pips:.1f}p)"
        )

    # Rejection candles (guard against flat zero-body doji noise)
    body_floor = max(last_bar.body, 0.5 * pip_size)
    rej_bull = (
        last_bar.bar_range > 0
        and z_now > -cfg.zscore_threshold  # closed back inside lower band
        and last_bar.lower_wick >= cfg.rejection_wick_body_ratio * body_floor
    )
    rej_bear = (
        last_bar.bar_range > 0
        and z_now < cfg.zscore_threshold  # closed back inside upper band
        and last_bar.upper_wick >= cfg.rejection_wick_body_ratio * body_floor
    )

    # Scoring (0-100)
    if preset.use_calibrated_weights:
        w_z, w_rsi, w_er, w_rp, w_rej = 30, 25, 15, 15, 15
    else:
        w_z, w_rsi, w_er, w_rp, w_rej = 30, 20, 20, 15, 15

    score_buy = (
        (w_z if z_prev <= -cfg.zscore_threshold else 0)
        + (w_rsi if min(rsi_prev, rsi_now) <= cfg.rsi_oversold else 0)
        + (w_er if er_now < cfg.er_max else 0)
        + (w_rp if rp_now <= cfg.range_pos_low else 0)
        + (w_rej if rej_bull else 0)
    )
    score_sell = (
        (w_z if z_prev >= cfg.zscore_threshold else 0)
        + (w_rsi if max(rsi_prev, rsi_now) >= cfg.rsi_overbought else 0)
        + (w_er if er_now < cfg.er_max else 0)
        + (w_rp if rp_now >= cfg.range_pos_high else 0)
        + (w_rej if rej_bear else 0)
    )

    metrics: Dict[str, float] = {
        "adx_h4": round(adx_now, 2),
        "ema_slope_norm": round(ema_slope_norm, 3),
        "atr_h4_pips": round(atr_h4_now / pip_size, 2),
        "atr_m15_pips": round(atr_pips, 2),
        "atr_ratio": round(atr_ratio, 3),
        "z_prev": round(z_prev, 3),
        "z_now": round(z_now, 3),
        "rsi_prev": round(rsi_prev, 2),
        "rsi_now": round(rsi_now, 2),
        "er20": round(er_now, 3),
        "range_pos_h4": round(rp_now, 3),
        "sma20": round(sma20_now, 6),
        "dist_to_sma_pips": round((sma20_now - last_bar.close) / pip_size, 2),
        "spread_pips": round(spread_pips, 2),
        "total_cost_pips": round(total_cost_pips, 2),
        "cost_ratio": round(cost_ratio, 4),
        "rej_bull": 1.0 if rej_bull else 0.0,
        "rej_bear": 1.0 if rej_bear else 0.0,
    }

    side: Optional[Side] = None
    note = ""

    if not reasons:
        buy_ok = score_buy >= cfg.score_threshold and (not preset.require_rejection_candle or rej_bull)
        sell_ok = score_sell >= cfg.score_threshold and (not preset.require_rejection_candle or rej_bear)
        if buy_ok and sell_ok:
            if score_buy > score_sell:
                sell_ok = False
            elif score_sell > score_buy:
                buy_ok = False
            else:
                reasons.append("ambiguous_dual_signal")
        if buy_ok and not reasons:
            if preset.require_sma_distance:
                room_pips = (sma20_now - last_bar.close) / pip_size
                if room_pips < preset.min_tp_pips:
                    reasons.append(
                        f"insufficient_room_to_sma_buy({room_pips:.1f}p<{preset.min_tp_pips:.1f}p)"
                    )
                else:
                    side = Side.BUY
                    note = f"BUY Z-regime reversion score={score_buy}"
            else:
                side = Side.BUY
                note = f"BUY Z-regime reversion score={score_buy}"
        elif sell_ok and not reasons:
            if preset.require_sma_distance:
                room_pips = (last_bar.close - sma20_now) / pip_size
                if room_pips < preset.min_tp_pips:
                    reasons.append(
                        f"insufficient_room_to_sma_sell({room_pips:.1f}p<{preset.min_tp_pips:.1f}p)"
                    )
                else:
                    side = Side.SELL
                    note = f"SELL Z-regime reversion score={score_sell}"
            else:
                side = Side.SELL
                note = f"SELL Z-regime reversion score={score_sell}"

    return StrategySignal(
        bar_time=last_bar.timestamp,
        allowed=(len(reasons) == 0 and side is not None),
        side=side,
        score_buy=score_buy,
        score_sell=score_sell,
        kill_switch_reasons=reasons,
        metrics=metrics,
        entry_ref_price=last_bar.close,
        tp_pips=round(tp_pips, 2),
        sl_pips=round(sl_pips, 2),
        max_bars_held=preset.max_bars_held,
        note=note,
    )
