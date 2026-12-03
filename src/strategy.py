"""Regime-aware rebalancing and drawdown-protection strategy agent."""

from __future__ import annotations

from decimal import Decimal
from typing import Mapping, Sequence

from .compliance import asset_restriction_codes, mark_to_market, post_trade_violations
from .ledger import floor_quantity, valid_price
from .models import Asset, AssetClass, ClientIPS, OrderProposal, RiskTier, Side

# Base asset-class target weights by risk tier and market regime.
# Weights sum to <= 1.0; the remainder is held in cash (always >= min_cash_floor).
_BASE_WEIGHTS: dict[RiskTier, dict[str, dict[AssetClass, Decimal]]] = {
    RiskTier.CONSERVATIVE: {
        "bull": {
            AssetClass.EQUITY: Decimal("0.20"),
            AssetClass.SOVEREIGN_BOND: Decimal("0.35"),
            AssetClass.CORPORATE_BOND: Decimal("0.15"),
            AssetClass.GOLD: Decimal("0.08"),
            AssetClass.TBILL: Decimal("0.10"),
        },
        "rate_hike": {
            AssetClass.EQUITY: Decimal("0.10"),
            AssetClass.SOVEREIGN_BOND: Decimal("0.25"),
            AssetClass.CORPORATE_BOND: Decimal("0.10"),
            AssetClass.GOLD: Decimal("0.12"),
            AssetClass.TBILL: Decimal("0.30"),
        },
        "flash_crash": {
            AssetClass.EQUITY: Decimal("0.05"),
            AssetClass.SOVEREIGN_BOND: Decimal("0.20"),
            AssetClass.CORPORATE_BOND: Decimal("0.05"),
            AssetClass.GOLD: Decimal("0.15"),
            AssetClass.TBILL: Decimal("0.40"),
        },
    },
    RiskTier.MODERATE: {
        "bull": {
            AssetClass.EQUITY: Decimal("0.45"),
            AssetClass.SOVEREIGN_BOND: Decimal("0.22"),
            AssetClass.CORPORATE_BOND: Decimal("0.15"),
            AssetClass.GOLD: Decimal("0.07"),
            AssetClass.TBILL: Decimal("0.04"),
        },
        "rate_hike": {
            AssetClass.EQUITY: Decimal("0.28"),
            AssetClass.SOVEREIGN_BOND: Decimal("0.20"),
            AssetClass.CORPORATE_BOND: Decimal("0.10"),
            AssetClass.GOLD: Decimal("0.12"),
            AssetClass.TBILL: Decimal("0.22"),
        },
        "flash_crash": {
            AssetClass.EQUITY: Decimal("0.15"),
            AssetClass.SOVEREIGN_BOND: Decimal("0.20"),
            AssetClass.CORPORATE_BOND: Decimal("0.05"),
            AssetClass.GOLD: Decimal("0.15"),
            AssetClass.TBILL: Decimal("0.35"),
        },
    },
    RiskTier.AGGRESSIVE: {
        "bull": {
            AssetClass.EQUITY: Decimal("0.65"),
            AssetClass.SOVEREIGN_BOND: Decimal("0.12"),
            AssetClass.CORPORATE_BOND: Decimal("0.12"),
            AssetClass.GOLD: Decimal("0.05"),
            AssetClass.TBILL: Decimal("0.02"),
        },
        "rate_hike": {
            AssetClass.EQUITY: Decimal("0.45"),
            AssetClass.SOVEREIGN_BOND: Decimal("0.15"),
            AssetClass.CORPORATE_BOND: Decimal("0.10"),
            AssetClass.GOLD: Decimal("0.10"),
            AssetClass.TBILL: Decimal("0.15"),
        },
        "flash_crash": {
            AssetClass.EQUITY: Decimal("0.25"),
            AssetClass.SOVEREIGN_BOND: Decimal("0.15"),
            AssetClass.CORPORATE_BOND: Decimal("0.05"),
            AssetClass.GOLD: Decimal("0.15"),
            AssetClass.TBILL: Decimal("0.35"),
        },
    },
}


class StrategyAgent:
    """Proposes deterministic rebalance orders respecting drift bands and drawdowns."""

    def __init__(
        self,
        drift_threshold: Decimal = Decimal("0.025"),
        rebalance_interval: int = 5,
        cash_buffer: Decimal = Decimal("0.01"),
        weight_buffer: Decimal = Decimal("0.01"),
    ) -> None:
        self.drift_threshold = drift_threshold
        self.rebalance_interval = rebalance_interval
        self.cash_buffer = cash_buffer
        self.weight_buffer = weight_buffer

    def target_weights(
        self,
        ips: ClientIPS,
        universe: Sequence[Asset],
        regime: str,
        drawdown_triggered: bool,
    ) -> dict[str, Decimal]:
        """Compute per-asset target weights for a client given regime and drawdown state."""
        effective_regime = "flash_crash" if drawdown_triggered else regime
        class_targets = dict(_BASE_WEIGHTS[ips.risk_tier].get(effective_regime, _BASE_WEIGHTS[ips.risk_tier]["bull"]))

        # Filter to mandate-eligible assets only.
        eligible_by_class: dict[AssetClass, list[Asset]] = {}
        for asset in universe:
            if not asset_restriction_codes(ips, asset):
                eligible_by_class.setdefault(asset.asset_class, []).append(asset)

        # Keep only asset classes that have at least one eligible instrument.
        active_class_weights = {
            ac: w for ac, w in class_targets.items() if ac in eligible_by_class and w > 0
        }
        investable_cap = Decimal(1) - (ips.min_cash_floor + self.cash_buffer)
        if investable_cap <= 0 or not active_class_weights:
            return {}

        raw_sum = sum(active_class_weights.values(), Decimal(0))
        scale = investable_cap / raw_sum if raw_sum > 0 else Decimal(0)
        single_cap = max(Decimal(0), ips.max_single_asset_weight - self.weight_buffer)

        targets: dict[str, Decimal] = {}
        for asset_class, class_weight in active_class_weights.items():
            assets = eligible_by_class[asset_class]
            per_asset = (class_weight * scale) / Decimal(len(assets))
            capped = min(per_asset, single_cap)
            for asset in assets:
                targets[asset.asset_id] = capped
        return targets

    def generate_proposals(
        self,
        day_index: int,
        ips: ClientIPS,
        universe: Sequence[Asset],
        prices: Mapping[str, Decimal],
        cash: Decimal,
        positions: Mapping[str, Decimal],
        regime: str,
        peak_nav: Decimal,
    ) -> list[OrderProposal]:
        """Generate ordered proposals (SELLs first, then BUYs) when drift, breach, or drawdown triggers."""
        nav = mark_to_market(cash, positions, prices)
        if nav <= 0:
            return []

        drawdown = (peak_nav - nav) / peak_nav if peak_nav > 0 else Decimal(0)
        drawdown_triggered = drawdown >= ips.max_drawdown
        passive_breach = bool(post_trade_violations(ips, cash, positions, prices))

        # Rebalance on day 0, flash crash, drawdown breach, passive policy drift, or periodic schedule.
        should_check = (
            day_index == 0
            or regime == "flash_crash"
            or drawdown_triggered
            or passive_breach
            or (day_index % self.rebalance_interval == 0)
        )
        if not should_check:
            return []

        targets = self.target_weights(ips, universe, regime, drawdown_triggered)
        sells: list[tuple[str, Decimal, str]] = []
        buys: list[tuple[str, Decimal, str]] = []

        all_asset_ids = sorted(set(targets.keys()) | set(positions.keys()))
        for asset_id in all_asset_ids:
            price = prices.get(asset_id, Decimal(0))
            if not valid_price(price):
                continue
            current_qty = positions.get(asset_id, Decimal(0))
            current_val = current_qty * price
            current_w = current_val / nav
            target_w = targets.get(asset_id, Decimal(0))
            drift = target_w - current_w

            # Force trim if an asset drifted above single-asset cap or if a passive policy breach occurred.
            over_cap = current_w > ips.max_single_asset_weight
            if (
                day_index != 0
                and not drawdown_triggered
                and not passive_breach
                and not over_cap
                and abs(drift) < self.drift_threshold
            ):
                continue

            delta_val = drift * nav
            qty = floor_quantity(abs(delta_val) / price)
            if qty <= 0:
                continue

            if delta_val < 0:
                if drawdown_triggered:
                    reason = "drawdown_derisk"
                elif passive_breach:
                    reason = "passive_breach_remediate"
                elif over_cap:
                    reason = "cap_trim"
                else:
                    reason = f"rebalance_{regime}"
                sells.append((asset_id, min(qty, current_qty), reason))
            else:
                reason = "initial_alloc" if day_index == 0 else f"rebalance_{regime}"
                buys.append((asset_id, qty, reason))

        proposals: list[OrderProposal] = []
        seq = 0
        for asset_id, qty, reason in sells:
            if qty <= 0:
                continue
            proposals.append(
                OrderProposal(
                    order_id=f"{ips.client_id}-D{day_index:03d}-{seq:02d}-SELL-{asset_id}",
                    client_id=ips.client_id,
                    asset_id=asset_id,
                    side=Side.SELL,
                    quantity=qty,
                    day_index=day_index,
                    reason=reason,
                )
            )
            seq += 1

        for asset_id, qty, reason in buys:
            if qty <= 0:
                continue
            proposals.append(
                OrderProposal(
                    order_id=f"{ips.client_id}-D{day_index:03d}-{seq:02d}-BUY-{asset_id}",
                    client_id=ips.client_id,
                    asset_id=asset_id,
                    side=Side.BUY,
                    quantity=qty,
                    day_index=day_index,
                    reason=reason,
                )
            )
            seq += 1

        return proposals