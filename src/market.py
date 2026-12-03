"""Seeded multi-regime market path. All prices are Decimal and offline."""

from __future__ import annotations

import random
from decimal import ROUND_HALF_EVEN, Decimal

from .models import Asset, AssetClass

TRADING_DAYS = 504
FLASH_CRASH_DAY = 252
PRICE_QUANTUM = Decimal("0.00000001")
_NOISE_BPS = 25

_INITIAL_PRICES: dict[str, Decimal] = {
    "EQ_AAPL": Decimal("150"),
    "EQ_MSFT": Decimal("300"),
    "EQ_JPM": Decimal("140"),
    "EQ_XOM": Decimal("110"),
    "EQ_MO": Decimal("50"),
    "SB_US10Y": Decimal("98"),
    "SB_DE10Y": Decimal("101"),
    "CB_IG": Decimal("99"),
    "CB_HY": Decimal("95"),
    "GOLD": Decimal("1800"),
    "TBILL": Decimal("100"),
}

UNIVERSE: tuple[Asset, ...] = (
    Asset(asset_id="EQ_AAPL", asset_class=AssetClass.EQUITY, sector="TECHNOLOGY", esg_restricted=False),
    Asset(asset_id="EQ_MSFT", asset_class=AssetClass.EQUITY, sector="TECHNOLOGY", esg_restricted=False),
    Asset(asset_id="EQ_JPM", asset_class=AssetClass.EQUITY, sector="FINANCIALS", esg_restricted=False),
    Asset(asset_id="EQ_XOM", asset_class=AssetClass.EQUITY, sector="ENERGY", esg_restricted=True),
    Asset(asset_id="EQ_MO", asset_class=AssetClass.EQUITY, sector="TOBACCO", esg_restricted=True),
    Asset(asset_id="SB_US10Y", asset_class=AssetClass.SOVEREIGN_BOND, sector="GOVERNMENT", esg_restricted=False),
    Asset(asset_id="SB_DE10Y", asset_class=AssetClass.SOVEREIGN_BOND, sector="GOVERNMENT", esg_restricted=False),
    Asset(asset_id="CB_IG", asset_class=AssetClass.CORPORATE_BOND, sector="INDUSTRIAL", esg_restricted=False),
    Asset(asset_id="CB_HY", asset_class=AssetClass.CORPORATE_BOND, sector="ENERGY", esg_restricted=True),
    Asset(asset_id="GOLD", asset_class=AssetClass.GOLD, sector="COMMODITY", esg_restricted=False),
    Asset(asset_id="TBILL", asset_class=AssetClass.TBILL, sector="GOVERNMENT", esg_restricted=False),
)

_DRIFT: dict[str, dict[AssetClass, Decimal]] = {
    "bull": {
        AssetClass.EQUITY: Decimal("0.0008"),
        AssetClass.SOVEREIGN_BOND: Decimal("0.0001"),
        AssetClass.CORPORATE_BOND: Decimal("0.0001"),
        AssetClass.GOLD: Decimal("0.0002"),
        AssetClass.TBILL: Decimal("0.0001"),
    },
    "rate_hike": {
        AssetClass.EQUITY: Decimal("-0.0002"),
        AssetClass.SOVEREIGN_BOND: Decimal("-0.0003"),
        AssetClass.CORPORATE_BOND: Decimal("-0.0004"),
        AssetClass.GOLD: Decimal("0.0001"),
        AssetClass.TBILL: Decimal("0.0002"),
    },
}

_FLASH_SHOCK: dict[AssetClass, Decimal] = {
    AssetClass.EQUITY: Decimal("-0.30"),
    AssetClass.SOVEREIGN_BOND: Decimal("-0.03"),
    AssetClass.CORPORATE_BOND: Decimal("-0.05"),
    AssetClass.GOLD: Decimal("0.02"),
    AssetClass.TBILL: Decimal("0"),
}


def regime_for_day(day_index: int) -> str:
    """Return bull, rate_hike, or flash_crash for a trading day."""
    if day_index == FLASH_CRASH_DAY:
        return "flash_crash"
    if 168 <= day_index < 336:
        return "rate_hike"
    return "bull"


def assets_by_id() -> dict[str, Asset]:
    return {asset.asset_id: asset for asset in UNIVERSE}


def _quantize_price(price: Decimal) -> Decimal:
    quantized = price.quantize(PRICE_QUANTUM, rounding=ROUND_HALF_EVEN)
    if quantized <= 0:
        return PRICE_QUANTUM
    return quantized


def simulate_market(seed: int = 42, n_days: int = TRADING_DAYS) -> tuple[dict[str, Decimal], ...]:
    """Build a deterministic price path of length ``n_days``.

    Each day consumes one bounded integer draw per asset so the seed stream does
    not depend on control flow. Flash-crash day replaces that noise with a fixed shock.
    """
    if n_days <= 0:
        raise ValueError("n_days must be positive")
    rng = random.Random(seed)
    prices = dict(_INITIAL_PRICES)
    if set(prices) != {asset.asset_id for asset in UNIVERSE}:
        raise RuntimeError("initial price map does not match the asset universe")
    series: list[dict[str, Decimal]] = []
    for day in range(n_days):
        updated: dict[str, Decimal] = {}
        for asset in UNIVERSE:
            noise_bps = rng.randint(-_NOISE_BPS, _NOISE_BPS)
            previous = prices[asset.asset_id]
            if day == FLASH_CRASH_DAY:
                shock = _FLASH_SHOCK[asset.asset_class]
            else:
                regime = "rate_hike" if 168 <= day < 336 else "bull"
                shock = _DRIFT[regime][asset.asset_class] + (Decimal(noise_bps) / Decimal(10000))
            updated[asset.asset_id] = _quantize_price(previous * (Decimal(1) + shock))
        prices = updated
        series.append(dict(updated))
    return tuple(series)
