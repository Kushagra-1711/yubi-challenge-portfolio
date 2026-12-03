"""Deterministic Investment Policy Statements for 50 client accounts."""

from __future__ import annotations

from decimal import Decimal

from .models import AssetClass, ClientIPS, RiskTier

N_CLIENTS = 50

_ALL_CLASSES: tuple[AssetClass, ...] = (
    AssetClass.EQUITY,
    AssetClass.SOVEREIGN_BOND,
    AssetClass.CORPORATE_BOND,
    AssetClass.GOLD,
    AssetClass.TBILL,
)

_TIER_LIMITS: dict[RiskTier, tuple[Decimal, Decimal, Decimal]] = {
    RiskTier.CONSERVATIVE: (Decimal("0.55"), Decimal("0.10"), Decimal("0.08")),
    RiskTier.MODERATE: (Decimal("0.60"), Decimal("0.05"), Decimal("0.12")),
    RiskTier.AGGRESSIVE: (Decimal("0.65"), Decimal("0.02"), Decimal("0.15")),
}


def build_clients(n_clients: int = N_CLIENTS) -> tuple[ClientIPS, ...]:
    """Create heterogeneous client mandates indexed only by client number."""
    if n_clients <= 0:
        raise ValueError("n_clients must be positive")
    clients: list[ClientIPS] = []
    for index in range(n_clients):
        tier = (RiskTier.CONSERVATIVE, RiskTier.MODERATE, RiskTier.AGGRESSIVE)[index % 3]
        max_weight, cash_floor, base_drawdown = _TIER_LIMITS[tier]
        allowed: list[AssetClass] = list(_ALL_CLASSES)
        if tier is RiskTier.CONSERVATIVE and index % 4 == 0:
            allowed = [asset_class for asset_class in allowed if asset_class is not AssetClass.EQUITY]
        if tier is RiskTier.MODERATE and index % 11 == 0:
            allowed = [asset_class for asset_class in allowed if asset_class is not AssetClass.CORPORATE_BOND]
        excluded_sectors: list[str] = []
        if index % 5 == 0:
            excluded_sectors.append("TOBACCO")
        if index % 7 == 0:
            excluded_sectors.append("ENERGY")
        excluded_assets: list[str] = []
        if index % 9 == 0:
            excluded_assets.append("EQ_JPM")
        clients.append(
            ClientIPS(
                client_id=f"C{index:03d}",
                risk_tier=tier,
                allowed_asset_classes=tuple(allowed),
                excluded_sectors=tuple(excluded_sectors),
                excluded_asset_ids=tuple(excluded_assets),
                esg_required=(index % 2 == 0),
                max_single_asset_weight=max_weight,
                min_cash_floor=cash_floor,
                max_drawdown=base_drawdown + (Decimal(index) * Decimal("0.0002")),
                initial_cash=Decimal(1_000_000) + (Decimal(index) * Decimal(25_000)),
            )
        )
    return tuple(clients)
