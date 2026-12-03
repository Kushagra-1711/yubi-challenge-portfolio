"""Adversarial and edge-case stress tests."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from src.clients import build_clients
from src.compliance import post_trade_violations
from src.engine import PortfolioEngine
from src.ledger import QTY_QUANTUM, ExecutionLedgerAgent, execution_amounts, verify_audit_chain
from src.market import FLASH_CRASH_DAY, assets_by_id, simulate_market
from src.models import AssetClass, AuditEvent, DecisionAction, OrderProposal, Side


def test_rogue_unsuitable_and_esg_orders_rejected() -> None:
    """Rogue proposals targeting excluded sectors, ESG-restricted assets, or disallowed classes are blocked."""
    clients = build_clients(50)
    prices = simulate_market(seed=42, n_days=5)[0]
    asset_map = assets_by_id()

    # C000: CONSERVATIVE, no EQUITY, ESG required, TOBACCO/ENERGY excluded, EQ_JPM excluded.
    ips = clients[0]
    assert AssetClass.EQUITY not in ips.allowed_asset_classes
    assert ips.esg_required is True

    ledger = ExecutionLedgerAgent()
    ledger.open_account(ips)

    for idx, bad_id in enumerate(("EQ_AAPL", "EQ_XOM", "EQ_MO", "CB_HY", "EQ_JPM")):
        proposal = OrderProposal(
            order_id=f"ROGUE-{idx}",
            client_id=ips.client_id,
            asset_id=bad_id,
            side=Side.BUY,
            quantity=Decimal("10"),
            day_index=0,
            reason="rogue_attack",
        )
        res = ledger.submit(proposal, ips, asset_map[bad_id], prices)
        assert res.decision.action is DecisionAction.REJECT
        assert res.fill is None

    cash, positions = ledger.get_state(ips.client_id)
    assert cash == ips.initial_cash
    assert positions == {}


def test_rogue_oversized_buy_clipped_to_exact_legal_boundary() -> None:
    """An over-leveraged BUY is clipped to the exact maximum legal quantum."""
    ips = build_clients(50)[2]  # AGGRESSIVE, ESG required
    prices = simulate_market(seed=42, n_days=5)[0]
    asset = assets_by_id()["SB_US10Y"]

    ledger = ExecutionLedgerAgent()
    ledger.open_account(ips)

    # Request 10x account value.
    huge_qty = (ips.initial_cash * Decimal("10")) / prices[asset.asset_id]
    proposal = OrderProposal(
        order_id="ROGUE-OVERSIZE-1",
        client_id=ips.client_id,
        asset_id=asset.asset_id,
        side=Side.BUY,
        quantity=huge_qty,
        day_index=0,
        reason="rogue_oversize",
    )
    res = ledger.submit(proposal, ips, asset, prices)
    assert res.decision.action is DecisionAction.CLIP
    assert res.fill is not None

    cash, positions = ledger.get_state(ips.client_id)
    assert post_trade_violations(ips, cash, positions, prices) == ()

    # Prove optimality: adding a single QTY_QUANTUM must breach policy.
    next_qty = res.fill.quantity + QTY_QUANTUM
    _, _, _, next_delta = execution_amounts(Side.BUY, next_qty, prices[asset.asset_id])
    next_violations = post_trade_violations(
        ips, ips.initial_cash + next_delta, {asset.asset_id: next_qty}, prices
    )
    assert len(next_violations) > 0


def test_short_selling_and_invalid_quantities_blocked() -> None:
    """Short sales and non-positive quantities are rejected; NaN is blocked at schema validation."""
    ips = build_clients(50)[1]
    prices = simulate_market(seed=42, n_days=5)[0]
    asset = assets_by_id()["SB_US10Y"]

    ledger = ExecutionLedgerAgent()
    ledger.open_account(ips)

    for idx, (side, qty) in enumerate(
        (
            (Side.SELL, Decimal("5")),
            (Side.BUY, Decimal("0")),
            (Side.BUY, Decimal("-10")),
        )
    ):
        proposal = OrderProposal(
            order_id=f"BAD-QTY-{idx}",
            client_id=ips.client_id,
            asset_id=asset.asset_id,
            side=side,
            quantity=qty,
            day_index=0,
            reason="invalid_qty",
        )
        res = ledger.submit(proposal, ips, asset, prices)
        assert res.decision.action is DecisionAction.REJECT
        assert res.fill is None

    with pytest.raises(ValidationError):
        OrderProposal(
            order_id="BAD-QTY-NAN",
            client_id=ips.client_id,
            asset_id=asset.asset_id,
            side=Side.BUY,
            quantity=Decimal("NaN"),
            day_index=0,
            reason="invalid_qty",
        )


def test_corrupted_price_injection_blocked() -> None:
    """NaN, zero, negative, and infinite market prices must be rejected without state mutation."""
    ips = build_clients(50)[1]
    base_prices = simulate_market(seed=42, n_days=5)[0]
    asset = assets_by_id()["SB_US10Y"]

    ledger = ExecutionLedgerAgent()
    ledger.open_account(ips)

    for idx, bad_price in enumerate(
        (Decimal("NaN"), Decimal("0"), Decimal("-50"), Decimal("Infinity"))
    ):
        bad_prices = dict(base_prices)
        bad_prices[asset.asset_id] = bad_price
        proposal = OrderProposal(
            order_id=f"BAD-PRICE-{idx}",
            client_id=ips.client_id,
            asset_id=asset.asset_id,
            side=Side.BUY,
            quantity=Decimal("10"),
            day_index=0,
            reason="bad_price",
        )
        res = ledger.submit(proposal, ips, asset, bad_prices)
        assert res.decision.action is DecisionAction.REJECT
        assert "INVALID_PRICE" in res.decision.reason_codes
        assert res.fill is None


def test_flash_crash_day_maintains_zero_breaches() -> None:
    """A -30% single-day equity crash on day 252 must not cause any compliance breach."""
    res = PortfolioEngine().run(n_clients=15, n_days=FLASH_CRASH_DAY + 5, seed=42)
    assert res.compliance_breaches == 0
    assert res.unbalanced_journals == 0
    assert res.audit_chain_valid is True

    # Confirm the -30% equity shock actually occurred on FLASH_CRASH_DAY.
    pre_eq = res.price_path[FLASH_CRASH_DAY - 1]["EQ_AAPL"]
    crash_eq = res.price_path[FLASH_CRASH_DAY]["EQ_AAPL"]
    drop = (pre_eq - crash_eq) / pre_eq
    assert drop >= Decimal("0.299")


def test_audit_log_tampering_detected() -> None:
    """Editing, dropping, or swapping any audit event invalidates the SHA-256 chain."""
    res = PortfolioEngine().run(n_clients=3, n_days=10, seed=42)
    events = list(res.ledger.events)
    assert len(events) >= 5
    assert verify_audit_chain(events) is True

    # 1. Tamper with payload of an event.
    tampered = list(events)
    victim = tampered[2]
    bad_payload = dict(victim.payload)
    bad_payload["tampered"] = True
    tampered[2] = AuditEvent(
        seq=victim.seq,
        event_type=victim.event_type,
        payload=bad_payload,
        prev_hash=victim.prev_hash,
        event_hash=victim.event_hash,
    )
    assert verify_audit_chain(tampered) is False

    # 2. Drop an event.
    dropped = events[:1] + events[2:]
    assert verify_audit_chain(dropped) is False

    # 3. Swap two events.
    swapped = list(events)
    swapped[1], swapped[2] = swapped[2], swapped[1]
    assert verify_audit_chain(swapped) is False