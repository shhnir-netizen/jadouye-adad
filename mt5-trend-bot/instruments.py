"""Instrument metadata, pip sizes, realistic cost/swap assumptions & USD pip values."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class InstrumentProfile:
    base_symbol: str
    digits: int
    point: float
    pip_size: float
    contract_size: float
    default_spread_pips: float
    default_commission_pips: float
    default_swap_pips_per_day: float  # Conservative average negative carry proxy in backtests
    default_slippage_pips: float


# Conservative ECN/Raw-like defaults for historical stress-testing (live MT5 uses real quotes/deals).
INSTRUMENT_PROFILES = {
    "EURUSD": InstrumentProfile("EURUSD", 5, 0.00001, 0.0001, 100000.0, 0.2, 0.5, 0.35, 0.10),
    "GBPUSD": InstrumentProfile("GBPUSD", 5, 0.00001, 0.0001, 100000.0, 0.4, 0.5, 0.35, 0.15),
    "USDJPY": InstrumentProfile("USDJPY", 3, 0.001, 0.01, 100000.0, 0.3, 0.5, 0.45, 0.15),
    "AUDUSD": InstrumentProfile("AUDUSD", 5, 0.00001, 0.0001, 100000.0, 0.3, 0.5, 0.30, 0.15),
    "USDCAD": InstrumentProfile("USDCAD", 5, 0.00001, 0.0001, 100000.0, 0.4, 0.5, 0.30, 0.15),
    "USDCHF": InstrumentProfile("USDCHF", 5, 0.00001, 0.0001, 100000.0, 0.4, 0.5, 0.40, 0.15),
    "EURGBP": InstrumentProfile("EURGBP", 5, 0.00001, 0.0001, 100000.0, 0.5, 0.5, 0.30, 0.15),
    "EURCHF": InstrumentProfile("EURCHF", 5, 0.00001, 0.0001, 100000.0, 0.6, 0.5, 0.35, 0.15),
    "EURJPY": InstrumentProfile("EURJPY", 3, 0.001, 0.01, 100000.0, 0.5, 0.5, 0.45, 0.20),
    "GBPJPY": InstrumentProfile("GBPJPY", 3, 0.001, 0.01, 100000.0, 0.8, 0.5, 0.55, 0.25),
    # Gold: 1 pip = $0.10 move (standard 2-digit quote: 10 points). 1 std lot = 100 oz -> $10/pip!
    "XAUUSD": InstrumentProfile("XAUUSD", 2, 0.01, 0.10, 100.0, 2.0, 0.5, 0.80, 0.40),
}


def canonical_symbol(symbol: str) -> str:
    """Strip common broker suffixes like EURUSD.m, EURUSD_i, EURUSDm."""
    cleaned = "".join(ch for ch in symbol.upper() if ch.isalpha())
    for key in INSTRUMENT_PROFILES:
        if cleaned.startswith(key):
            return key
    if cleaned.startswith("GOLD"):
        return "XAUUSD"
    return cleaned[:6]


def get_instrument_profile(symbol: str) -> InstrumentProfile:
    canon = canonical_symbol(symbol)
    if canon in INSTRUMENT_PROFILES:
        return INSTRUMENT_PROFILES[canon]
    if "JPY" in canon:
        return InstrumentProfile(canon, 3, 0.001, 0.01, 100000.0, 0.8, 0.5, 0.45, 0.20)
    if "XAU" in canon:
        return InstrumentProfile(canon, 2, 0.01, 0.10, 100.0, 2.5, 0.5, 0.80, 0.50)
    return InstrumentProfile(canon, 5, 0.00001, 0.0001, 100000.0, 0.6, 0.5, 0.35, 0.20)


def infer_pip_size_from_digits(symbol: str, digits: int) -> float:
    """Derive broker-accurate pip size from MT5 symbol digits."""
    canon = canonical_symbol(symbol)
    if canon == "XAUUSD" or "XAU" in canon:
        return 0.10
    if digits in (3, 5):
        return 10.0 ** (-(digits - 1))
    return 10.0 ** (-digits)


def calc_usd_pip_value_per_lot(
    symbol: str,
    ref_price: float,
    contract_size: float,
    pip_size: float,
    gbpusd_rate: float = 1.284,
    usdchf_rate: float = 0.89,
    usdcad_rate: float = 1.40,
    usdjpy_rate: float = 154.0,
) -> float:
    """Approximate USD pip value per standard lot for simulation & paper trading.

    Live MT5 execution ALWAYS uses mt5.order_calc_profit() for exact account-currency math.
    """
    canon = canonical_symbol(symbol)
    quote_val = contract_size * pip_size
    if canon.endswith("USD") or canon == "XAUUSD":
        return quote_val
    if canon == "USDJPY" and ref_price > 0:
        return quote_val / ref_price
    if canon == "USDCHF" and ref_price > 0:
        return quote_val / ref_price
    if canon == "USDCAD" and ref_price > 0:
        return quote_val / ref_price
    if canon.endswith("GBP"):
        return quote_val * gbpusd_rate
    if canon.endswith("CHF") and usdchf_rate > 0:
        return quote_val / usdchf_rate
    if canon.endswith("JPY") and usdjpy_rate > 0:
        return quote_val / usdjpy_rate
    if canon.endswith("CAD") and usdcad_rate > 0:
        return quote_val / usdcad_rate
    return quote_val
