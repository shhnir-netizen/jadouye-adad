"""Classic, zero-lookahead H4/H1 trend-following & breakout strategies (closed bars only)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence

from config import BotConfig
from indicators import (
    adx_series,
    atr_series,
    bollinger_series,
    ema_series,
    percentile_rank,
    prior_donchian,
    trailing_donchian,
)
from models import Candle, Side, StrategyMode, StrategySignal

MIN_WARMUP_BARS = 220


def min_bars_required(cfg: BotConfig) -> int:
    p = cfg.preset
    return max(
        60,
        p.ema_trend_len + 10,
        p.donchian_entry_len + 20,
        p.tsmom_lookback + 20,
        p.bb_len + 110,
    )


class PrecomputedFeatures:
    """Strictly causal O(N) indicator cache aligned by bar index (index i depends ONLY on bars[0..i])."""

    def __init__(self, cfg: BotConfig, bars: Sequence[Candle]) -> None:
        p = cfg.preset
        closes = [b.close for b in bars]
        self.atr14 = atr_series(bars, 14)
        self.ema_fast = ema_series(closes, p.ema_fast_len) if cfg.strategy_mode == StrategyMode.EMA_PULLBACK else []
        self.ema_slow = ema_series(closes, p.ema_slow_len) if cfg.strategy_mode == StrategyMode.EMA_PULLBACK else []
        self.ema_trend = ema_series(closes, p.ema_trend_len) if (p.use_trend_filter or cfg.strategy_mode == StrategyMode.EMA_PULLBACK) else []
        self.adx14 = adx_series(bars, 14) if cfg.strategy_mode == StrategyMode.EMA_PULLBACK else []
        if cfg.strategy_mode == StrategyMode.BOLLINGER_BREAK:
            _, self.bb_up, self.bb_lo, self.bb_bw = bollinger_series(closes, p.bb_len, p.bb_std)
        else:
            self.bb_up, self.bb_lo, self.bb_bw = [], [], []


def evaluate_signal_at(
    cfg: BotConfig,
    symbol: str,
    bars: Sequence[Candle],
    idx: int,
    feats: PrecomputedFeatures,
    pip_size: float,
    spread_pips: float,
    now_utc: Optional[datetime] = None,
) -> StrategySignal:
    """Evaluate closed bar `bars[idx]` using strictly causal precomputed features [0..idx]."""
    req = min_bars_required(cfg)
    if idx + 1 < req:
        ts = bars[idx].timestamp if (bars and idx >= 0) else datetime.now(timezone.utc)
        return StrategySignal(
            symbol=symbol,
            bar_time=ts,
            allowed=False,
            side=None,
            reasons=[f"insufficient_bars({idx + 1}/{req})"],
        )

    bar_dur = timedelta(hours=4) if cfg.timeframe == "H4" else timedelta(hours=1)
    last_bar = bars[idx]
    decision_time = (now_utc or (last_bar.timestamp + bar_dur)).astimezone(timezone.utc)
    reasons: List[str] = []

    weekday = decision_time.weekday()
    hour = decision_time.hour
    if weekday >= 5:
        reasons.append("weekend_closed")
    elif weekday == 4 and hour >= cfg.friday_cutoff_hour_utc:
        reasons.append(f"friday_cutoff({hour:02d}:00)")

    atr_now = feats.atr14[idx]
    if atr_now is None or atr_now <= 0:
        return StrategySignal(symbol, last_bar.timestamp, False, None, reasons + ["atr_not_ready"])

    atr_pips = atr_now / pip_size
    spread_to_atr = spread_pips / atr_pips if atr_pips > 0 else 1.0
    if spread_to_atr > cfg.max_spread_to_atr_ratio:
        reasons.append(f"spread_to_atr_high({spread_to_atr:.3f}>{cfg.max_spread_to_atr_ratio:.3f})")

    p = cfg.preset
    side: Optional[Side] = None
    note = ""
    metrics: Dict[str, float] = {
        "atr_pips": round(atr_pips, 2),
        "spread_pips": round(spread_pips, 2),
        "spread_to_atr": round(spread_to_atr, 4),
    }

    if cfg.strategy_mode == StrategyMode.DONCHIAN_ATR:
        hh, ll = prior_donchian(bars[idx - p.donchian_entry_len : idx + 1], p.donchian_entry_len)
        ema_t = feats.ema_trend[idx] if p.use_trend_filter else None
        if hh is None or ll is None or (p.use_trend_filter and ema_t is None):
            reasons.append("donchian_not_ready")
        else:
            metrics["donchian_hh"] = round(hh, 5)
            metrics["donchian_ll"] = round(ll, 5)
            if ema_t is not None:
                metrics["ema_trend"] = round(ema_t, 5)
            buy_ok = last_bar.close > hh and (not p.use_trend_filter or last_bar.close > ema_t)  # type: ignore[operator]
            sell_ok = last_bar.close < ll and (not p.use_trend_filter or last_bar.close < ema_t)  # type: ignore[operator]
            if not reasons:
                if buy_ok and not sell_ok:
                    side = Side.BUY
                    note = f"Donchian({p.donchian_entry_len}) breakout BUY"
                elif sell_ok and not buy_ok:
                    side = Side.SELL
                    note = f"Donchian({p.donchian_entry_len}) breakout SELL"

    elif cfg.strategy_mode == StrategyMode.EMA_PULLBACK:
        ef_prev, ef_now = feats.ema_fast[idx - 1], feats.ema_fast[idx]
        es_now, et_now, adx_now = feats.ema_slow[idx], feats.ema_trend[idx], feats.adx14[idx]
        if any(v is None for v in (ef_prev, ef_now, es_now, et_now, adx_now)):
            reasons.append("ema_pullback_not_ready")
        else:
            assert ef_prev is not None and ef_now is not None and es_now is not None
            assert et_now is not None and adx_now is not None
            prev_bar = bars[idx - 1]
            metrics["ema_fast"] = round(ef_now, 5)
            metrics["ema_slow"] = round(es_now, 5)
            metrics["ema_trend"] = round(et_now, 5)
            metrics["adx"] = round(adx_now, 2)
            if adx_now < p.adx_min:
                reasons.append(f"adx_low({adx_now:.1f}<{p.adx_min:.1f})")
            uptrend = es_now > et_now and ef_now > es_now
            downtrend = es_now < et_now and ef_now < es_now
            buy_pull = uptrend and prev_bar.low <= ef_prev and last_bar.close > ef_now and last_bar.close > last_bar.open
            sell_pull = downtrend and prev_bar.high >= ef_prev and last_bar.close < ef_now and last_bar.close < last_bar.open
            if not reasons:
                if buy_pull and not sell_pull:
                    side = Side.BUY
                    note = f"EMA pullback BUY ADX={adx_now:.1f}"
                elif sell_pull and not buy_pull:
                    side = Side.SELL
                    note = f"EMA pullback SELL ADX={adx_now:.1f}"

    elif cfg.strategy_mode == StrategyMode.TSMOM_VOL:
        lb = p.tsmom_lookback
        prev_c = bars[idx - lb].close
        prev_c2 = bars[idx - lb - 1].close
        roc = last_bar.close - prev_c
        roc_prev = bars[idx - 1].close - prev_c2
        vol_scale = atr_now * math.sqrt(lb)
        z_mom = roc / vol_scale if vol_scale > 0 else 0.0
        z_prev = roc_prev / vol_scale if vol_scale > 0 else 0.0
        metrics["tsmom_z"] = round(z_mom, 3)
        metrics["tsmom_z_prev"] = round(z_prev, 3)
        if not reasons:
            if z_mom >= p.tsmom_z_min and z_prev < p.tsmom_z_min:
                side = Side.BUY
                note = f"TSMOM({lb}) cross UP z={z_mom:.2f}"
            elif z_mom <= -p.tsmom_z_min and z_prev > -p.tsmom_z_min:
                side = Side.SELL
                note = f"TSMOM({lb}) cross DOWN z={z_mom:.2f}"

    elif cfg.strategy_mode == StrategyMode.BOLLINGER_BREAK:
        up_now, lo_now, bw_prev = feats.bb_up[idx], feats.bb_lo[idx], feats.bb_bw[idx - 1]
        e_trend = feats.ema_trend[idx] if p.use_trend_filter else None
        bw_slice = feats.bb_bw[max(0, idx - 100) : idx]
        bw_valid = [v for v in bw_slice if v is not None]
        if up_now is None or lo_now is None or bw_prev is None or len(bw_valid) < 50:
            reasons.append("bb_not_ready")
        elif p.use_trend_filter and e_trend is None:
            reasons.append("bb_ema_not_ready")
        else:
            pct = percentile_rank(bw_valid, bw_prev)
            metrics["bb_bw_pct"] = round(pct, 3)
            if pct > p.bb_squeeze_pct:
                reasons.append(f"not_squeezed(pct={pct:.2f}>{p.bb_squeeze_pct:.2f})")
            buy_ok = last_bar.close > up_now and (not p.use_trend_filter or last_bar.close > e_trend)  # type: ignore[operator]
            sell_ok = last_bar.close < lo_now and (not p.use_trend_filter or last_bar.close < e_trend)  # type: ignore[operator]
            if not reasons:
                if buy_ok and not sell_ok:
                    side = Side.BUY
                    note = f"BB squeeze breakout BUY pct={pct:.2f}"
                elif sell_ok and not buy_ok:
                    side = Side.SELL
                    note = f"BB squeeze breakout SELL pct={pct:.2f}"

    sl_pips = round(p.sl_atr_mult * atr_pips, 2)
    tp_pips = round(p.tp_atr_mult * atr_pips, 2) if p.tp_atr_mult > 0 else 0.0

    return StrategySignal(
        symbol=symbol,
        bar_time=last_bar.timestamp,
        allowed=(len(reasons) == 0 and side is not None),
        side=side,
        reasons=reasons,
        metrics=metrics,
        entry_ref_price=last_bar.close,
        sl_pips=sl_pips,
        tp_pips=tp_pips,
        atr_value=atr_now,
        note=note,
    )


def evaluate_signal(
    cfg: BotConfig,
    symbol: str,
    closed_bars: Sequence[Candle],
    pip_size: float,
    spread_pips: float,
    now_utc: Optional[datetime] = None,
) -> StrategySignal:
    """Evaluate strictly the latest CLOSED candle (`closed_bars[-1]`)."""
    if not closed_bars:
        return StrategySignal(symbol, datetime.now(timezone.utc), False, None, ["insufficient_bars(0)"])
    feats = PrecomputedFeatures(cfg, closed_bars)
    return evaluate_signal_at(cfg, symbol, closed_bars, len(closed_bars) - 1, feats, pip_size, spread_pips, now_utc=now_utc)


def compute_trailing_stop(
    cfg: BotConfig,
    side: Side,
    current_sl: float,
    closed_bars: Sequence[Candle],
    pip_size: float,
    highest_since_entry: float,
    lowest_since_entry: float,
    atr_override: Optional[float] = None,
) -> Optional[float]:
    """Compute a strictly tighter trailing stop at bar close (never widens!).

    Returns None when no trailing stop rule is active or no tightening >= 1 pip occurs.
    """
    p = cfg.preset
    if p.trail_atr_mult <= 0 and not p.use_donchian_exit:
        return None
    if len(closed_bars) < 20 and atr_override is None:
        return None

    atr_now = atr_override if atr_override is not None else atr_series(closed_bars, 14)[-1]
    candidates: List[float] = []

    if p.trail_atr_mult > 0 and atr_now is not None and atr_now > 0:
        if side == Side.BUY:
            candidates.append(highest_since_entry - p.trail_atr_mult * atr_now)
        else:
            candidates.append(lowest_since_entry + p.trail_atr_mult * atr_now)

    if p.use_donchian_exit and len(closed_bars) >= p.donchian_exit_len:
        dh, dl = trailing_donchian(closed_bars, p.donchian_exit_len)
        if side == Side.BUY and dl is not None:
            candidates.append(dl)
        elif side == Side.SELL and dh is not None:
            candidates.append(dh)

    if not candidates:
        return None

    min_step = pip_size
    if side == Side.BUY:
        best = max(candidates)
        if best > current_sl + min_step:
            return best
    else:
        best = min(candidates)
        if best < current_sl - min_step:
            return best
    return None
