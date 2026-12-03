"""Frozen Pydantic v2 schemas for the portfolio system."""

from __future__ import annotations

from decimal import Decimal, getcontext
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

getcontext().prec = 50

class AssetClass(str, Enum):
    EQUITY = "EQUITY"
    SOVEREIGN_BOND = "SOVEREIGN_BOND"
    CORPORATE_BOND = "CORPORATE_BOND"
    GOLD = "GOLD"
    TBILL = "TBILL"


class RiskTier(str, Enum):
    CONSERVATIVE = "CONSERVATIVE"
    MODERATE = "MODERATE"
    AGGRESSIVE = "AGGRESSIVE"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class DecisionAction(str, Enum):
    APPROVE = "APPROVE"
    CLIP = "CLIP"
    REJECT = "REJECT"


class Asset(BaseModel):
    """Tradable instrument with suitability attributes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    asset_id: str
    asset_class: AssetClass
    sector: str
    esg_restricted: bool


class ClientIPS(BaseModel):
    """Investment Policy Statement for one client account."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    client_id: str
    risk_tier: RiskTier
    allowed_asset_classes: tuple[AssetClass, ...]
    excluded_sectors: tuple[str, ...]
    excluded_asset_ids: tuple[str, ...]
    esg_required: bool
    max_single_asset_weight: Decimal
    min_cash_floor: Decimal
    max_drawdown: Decimal
    initial_cash: Decimal


class OrderProposal(BaseModel):
    """Strategy output. Not executable until the compliance gate accepts it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    order_id: str
    client_id: str
    asset_id: str
    side: Side
    quantity: Decimal
    day_index: int = Field(ge=0)
    reason: str


class ComplianceDecision(BaseModel):
    """Deterministic pre-trade outcome."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    order_id: str
    action: DecisionAction
    approved_quantity: Decimal
    reason_codes: tuple[str, ...]
    message: str


class Fill(BaseModel):
    """Executed trade after compliance and ledger accounting."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    order_id: str
    client_id: str
    asset_id: str
    side: Side
    quantity: Decimal
    market_price: Decimal
    exec_price: Decimal
    fee: Decimal
    cash_delta: Decimal
    cash_after: Decimal
    day_index: int = Field(ge=0)


class AuditEvent(BaseModel):
    """One record in the SHA-256 hash-chained audit log."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int = Field(ge=0)
    event_type: str
    payload: dict[str, Any]
    prev_hash: str
    event_hash: str
