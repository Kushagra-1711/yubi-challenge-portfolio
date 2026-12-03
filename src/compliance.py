"""Non-bypassable pre-trade gate. Decisions are APPROVE, CLIP, or REJECT."""

from __future__ import annotations

from decimal import Decimal
from typing import Mapping

from .ledger import execution_amounts, floor_quantity, valid_price
from .models import (
    Asset,
    ClientIPS,
    ComplianceDecision,
    DecisionAction,
    OrderProposal,
    Side,
)


def asset_restriction_codes(ips: ClientIPS, asset: Asset) -> tuple[str, ...]:
    """Reason codes that make an asset unsuitable for this mandate."""
    codes: list[str] = []
    if asset.asset_class not in ips.allowed_asset_classes:
        codes.append("ASSET_CLASS_NOT_ALLOWED")
    if asset.sector in ips.excluded_sectors:
        codes.append("SECTOR_EXCLUDED")
    if asset.asset_id in ips.excluded_asset_ids:
        codes.append("ASSET_EXCLUDED")
    if ips.esg_required and asset.esg_restricted:
        codes.append("ESG_RESTRICTED")
    return tuple(codes)


def mark_to_market(cash: Decimal, positions: Mapping[str, Decimal], prices: Mapping[str, Decimal]) -> Decimal:
    total = cash
    for asset_id, quantity in positions.items():
        if quantity == 0:
            continue
        total += quantity * prices[asset_id]
    return total


def post_trade_violations(
    ips: ClientIPS,
    cash: Decimal,
    positions: Mapping[str, Decimal],
    prices: Mapping[str, Decimal],
) -> tuple[str, ...]:
    """Exact post-trade limit checks. Comparisons avoid a rounding division."""
    if cash < 0:
        return ("NEGATIVE_CASH",)
    nav = cash
    market_values: dict[str, Decimal] = {}
    for asset_id, quantity in positions.items():
        if quantity < 0:
            return ("NEGATIVE_POSITION",)
        if quantity == 0:
            continue
        price = prices[asset_id]
        if not valid_price(price):
            return ("INVALID_PRICE",)
        market_value = quantity * price
        market_values[asset_id] = market_value
        nav += market_value
    if nav <= 0:
        return ("NON_POSITIVE_NAV",)
    codes: list[str] = []
    if cash < ips.min_cash_floor * nav:
        codes.append("CASH_FLOOR")
    for asset_id, market_value in market_values.items():
        if market_value > ips.max_single_asset_weight * nav:
            codes.append(f"MAX_SINGLE_ASSET_WEIGHT:{asset_id}")
    return tuple(codes)


class ComplianceGateAgent:
    """Deterministic suitability, concentration, and cash-floor gate."""

    def evaluate(
        self,
        proposal: OrderProposal,
        ips: ClientIPS,
        asset: Asset,
        prices: Mapping[str, Decimal],
        cash: Decimal,
        positions: Mapping[str, Decimal],
    ) -> ComplianceDecision:
        if proposal.client_id != ips.client_id:
            return self._reject(proposal, ("CLIENT_MISMATCH",), "proposal client does not match the IPS")
        if not proposal.order_id:
            return self._reject(proposal, ("EMPTY_ORDER_ID",), "order id is empty")
        if proposal.asset_id != asset.asset_id:
            return self._reject(proposal, ("ASSET_MISMATCH",), "proposal asset does not match the instrument")
        restrictions = asset_restriction_codes(ips, asset)
        if restrictions:
            return self._reject(proposal, restrictions, "asset is outside the client mandate")
        market_price = prices.get(proposal.asset_id, Decimal("NaN"))
        if not valid_price(market_price):
            return self._reject(proposal, ("INVALID_PRICE",), "price must be a positive finite Decimal")
        for asset_id, quantity in positions.items():
            if quantity != 0 and asset_id not in prices:
                return self._reject(proposal, ("INVALID_PRICE",), "held asset is missing a price")
            held_price = prices.get(asset_id, Decimal(0))
            if quantity != 0 and not valid_price(held_price):
                return self._reject(proposal, ("INVALID_PRICE",), "held asset has a non-positive price")
        if not isinstance(proposal.quantity, Decimal) or not proposal.quantity.is_finite() or proposal.quantity <= 0:
            return self._reject(proposal, ("NON_POSITIVE_QUANTITY",), "quantity must be a positive finite Decimal")

        requested = floor_quantity(proposal.quantity)
        if requested <= 0:
            return self._reject(proposal, ("NON_POSITIVE_QUANTITY",), "quantity rounds below the lot size")

        if proposal.side is Side.SELL:
            return self._decide_sell(proposal, ips, prices, cash, positions, market_price, requested)
        if proposal.side is Side.BUY:
            return self._decide_buy(proposal, ips, prices, cash, positions, market_price, requested)
        return self._reject(proposal, ("INVALID_SIDE",), "side is not buy or sell")

    def _decide_sell(
        self,
        proposal: OrderProposal,
        ips: ClientIPS,
        prices: Mapping[str, Decimal],
        cash: Decimal,
        positions: Mapping[str, Decimal],
        market_price: Decimal,
        requested: Decimal,
    ) -> ComplianceDecision:
        held = positions.get(proposal.asset_id, Decimal(0))
        if held <= 0:
            return self._reject(proposal, ("NO_POSITION",), "sell exceeds a flat position")
        capped = requested if requested <= held else floor_quantity(held)
        if capped <= 0:
            return self._reject(proposal, ("NO_POSITION",), "no positive lot available to sell")
        legal = self._max_feasible(proposal, ips, prices, cash, positions, market_price, capped, Side.SELL)
        if legal <= 0:
            return self._reject(proposal, ("ZERO_AFTER_CLIP",), "no sell size keeps the account inside policy")
        reason_codes: list[str] = []
        if requested > held:
            reason_codes.append("POSITION_LIMIT")
        if legal < requested:
            reason_codes.append("CLIPPED_TO_BOUNDARY")
            return self._clip(proposal, legal, tuple(reason_codes), "sell resized to the legal boundary")
        return self._approve(proposal, legal)

    def _decide_buy(
        self,
        proposal: OrderProposal,
        ips: ClientIPS,
        prices: Mapping[str, Decimal],
        cash: Decimal,
        positions: Mapping[str, Decimal],
        market_price: Decimal,
        requested: Decimal,
    ) -> ComplianceDecision:
        original_ok, original_codes = self._constraint_flags(
            proposal, ips, prices, cash, positions, market_price, requested, Side.BUY
        )
        if original_ok:
            return self._approve(proposal, requested)
        legal = self._max_feasible(proposal, ips, prices, cash, positions, market_price, requested, Side.BUY)
        if legal <= 0:
            codes = original_codes or ("ZERO_AFTER_CLIP",)
            return self._reject(proposal, codes, "no buy size keeps cash and concentration inside policy")
        codes = tuple(original_codes) + ("CLIPPED_TO_BOUNDARY",)
        return self._clip(proposal, legal, codes, "buy resized to the exact legal boundary")

    def _max_feasible(
        self,
        proposal: OrderProposal,
        ips: ClientIPS,
        prices: Mapping[str, Decimal],
        cash: Decimal,
        positions: Mapping[str, Decimal],
        market_price: Decimal,
        requested: Decimal,
        side: Side,
    ) -> Decimal:
        from .ledger import QTY_QUANTUM

        hi = int((requested / QTY_QUANTUM).to_integral_value(rounding=ROUND_DOWN))
        lo = 0
        best = 0
        while lo <= hi:
            mid = (lo + hi) // 2
            quantity = Decimal(mid) * QTY_QUANTUM
            ok, _ = self._constraint_flags(proposal, ips, prices, cash, positions, market_price, quantity, side)
            if ok:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        legal = Decimal(best) * QTY_QUANTUM
        ok, _ = self._constraint_flags(proposal, ips, prices, cash, positions, market_price, legal, side)
        if not ok:
            return Decimal(0)
        return legal

    def _constraint_flags(
        self,
        proposal: OrderProposal,
        ips: ClientIPS,
        prices: Mapping[str, Decimal],
        cash: Decimal,
        positions: Mapping[str, Decimal],
        market_price: Decimal,
        quantity: Decimal,
        side: Side,
    ) -> tuple[bool, tuple[str, ...]]:
        if quantity < 0:
            return False, ("NON_POSITIVE_QUANTITY",)
        if quantity == 0:
            violations = post_trade_violations(ips, cash, positions, prices)
            return (not violations), violations
        held = positions.get(proposal.asset_id, Decimal(0))
        if side is Side.SELL and quantity > held:
            return False, ("POSITION_LIMIT",)
        _, _, _, cash_delta = execution_amounts(side, quantity, market_price)
        projected = dict(positions)
        if side is Side.BUY:
            projected[proposal.asset_id] = held + quantity
        else:
            projected[proposal.asset_id] = held - quantity
        violations = post_trade_violations(ips, cash + cash_delta, projected, prices)
        hard = [code for code in violations if code in {"NEGATIVE_CASH", "NEGATIVE_POSITION", "INVALID_PRICE", "NON_POSITIVE_NAV"}]
        if any(code == "CASH_FLOOR" or code.startswith("MAX_SINGLE_ASSET_WEIGHT") for code in violations):
            hard.extend(code for code in violations if code not in hard)
        return (not violations), tuple(hard)

    def _approve(self, proposal: OrderProposal, quantity: Decimal) -> ComplianceDecision:
        return ComplianceDecision(
            order_id=proposal.order_id,
            action=DecisionAction.APPROVE,
            approved_quantity=quantity,
            reason_codes=("OK",),
            message="order is inside the investment policy",
        )

    def _clip(
        self,
        proposal: OrderProposal,
        quantity: Decimal,
        reason_codes: tuple[str, ...],
        message: str,
    ) -> ComplianceDecision:
        return ComplianceDecision(
            order_id=proposal.order_id,
            action=DecisionAction.CLIP,
            approved_quantity=quantity,
            reason_codes=reason_codes,
            message=message,
        )

    def _reject(self, proposal: OrderProposal, reason_codes: tuple[str, ...], message: str) -> ComplianceDecision:
        return ComplianceDecision(
            order_id=proposal.order_id,
            action=DecisionAction.REJECT,
            approved_quantity=Decimal(0),
            reason_codes=reason_codes,
            message=message,
        )


# Imported lazily by the binary search above to keep the quantum next to the ledger.
from decimal import ROUND_DOWN  # noqa: E402
